"""验证 Hook 编排、统一结果类型和审计失败，不访问模型 API。"""

import json

import pytest
from pydantic import BaseModel, ConfigDict

from repoharness.contracts import ToolCall, ToolDefinition, ToolResult
from repoharness.execution.config import TaskConfig
from repoharness.permissions.policy import PermissionPolicy, ToolPolicy
from repoharness.tools.base import ToolError
from repoharness.tools.edit_file import EditFileTool
from repoharness.tools.read_file import ReadFileTool
from repoharness.tools.registry import ToolRegistry
from repoharness.workspaces.copy_workspace import create_workspace


class EchoArgs(BaseModel):
    """用严格参数模型模拟工具自己的字段校验。"""

    model_config = ConfigDict(strict=True, extra="forbid")
    value: str


class ProbeTool:
    """记录实际 invoke 调用，并可模拟底层失败或用户中断。"""

    definition = ToolDefinition(name="echo", description="测试工具", parameters={})

    def __init__(self, events, error=None):
        """绑定当前测试的事件列表和预设异常。"""
        self.events = events
        self.error = error

    def invoke(self, arguments):
        """记录执行顺序，校验字段后返回文本或抛出预设异常。"""
        self.events.append("invoke")
        args = EchoArgs.model_validate(arguments)
        if self.error is not None:
            raise self.error
        return args.value


class ObservedPolicy(ToolPolicy):
    """记录 Hook 的调用顺序，验证拦截后不会执行工具。"""

    def __init__(self, events, *, deny=False):
        """共享事件列表，可选择在 before_tool 阶段拒绝本次调用。"""
        self.events = events
        self.deny = deny

    def before_tool(self, call, tools):
        """先记录执行前事件，再使用真实基础检查或模拟权限拒绝。"""
        self.events.append("before")
        if self.deny:
            raise ToolError("permission_denied", "本次调用被拒绝")
        return super().before_tool(call, tools)

    def after_tool(self, call, *, output="", error=None):
        """记录唯一的执行后事件，并委托真实策略生成结果。"""
        self.events.append("after")
        return super().after_tool(call, output=output, error=error)


def test_success_flows_through_hooks_once():
    """成功路径严格按 before、invoke、after 执行，并只返回 ToolResult。"""
    events = []
    registry = ToolRegistry([ProbeTool(events)], policy=ObservedPolicy(events))
    result = registry.execute(ToolCall(id="one", name="echo", arguments='{"value":"hello"}'))
    assert events == ["before", "invoke", "after"]
    assert isinstance(result, ToolResult)
    assert result.model_dump() == {"ok": True, "output": "hello", "error_type": None}


@pytest.mark.parametrize(
    "name, arguments, error_type",
    [
        ("missing", "{}", "unknown_tool"),
        ("echo", "{", "invalid_arguments"),
        ("echo", "[]", "invalid_arguments"),
        ("echo", "null", "invalid_arguments"),
        ("echo", "1", "invalid_arguments"),
        ("echo", '"text"', "invalid_arguments"),
        ("echo", " " * 64001, "invalid_arguments"),
        ("echo", "[" * 1100, "invalid_arguments"),
    ],
    ids=["unknown", "bad-json", "array", "null", "number", "string", "too-large", "too-deep"],
)
def test_bad_input_skips_invoke_but_still_finishes(name, arguments, error_type):
    """工具不存在或 JSON 非法时跳过执行，后置 Hook 仍统一返回失败。"""
    events = []
    registry = ToolRegistry([ProbeTool(events)], policy=ObservedPolicy(events))
    result = registry.execute(ToolCall(id="one", name=name, arguments=arguments))
    assert events == ["before", "after"]
    assert isinstance(result, ToolResult)
    assert not result.ok and result.error_type == error_type


def test_permission_denial_skips_invoke():
    """前置权限拒绝后不能触及工具主体，错误由后置 Hook 归一。"""
    events = []
    registry = ToolRegistry([ProbeTool(events)], policy=ObservedPolicy(events, deny=True))
    result = registry.execute(ToolCall(id="one", name="echo"))
    assert events == ["before", "after"]
    assert result.error_type == "permission_denied"


def test_schema_failure_is_normalized_without_echoing_bad_value():
    """工具的字段校验异常也被 after_tool 统一转换，并隐藏错误输入值。"""
    events = []
    registry = ToolRegistry([ProbeTool(events)], policy=ObservedPolicy(events))
    result = registry.execute(
        ToolCall(id="one", name="echo", arguments='{"value":{"secret":"private-value"}}')
    )
    assert events == ["before", "invoke", "after"]
    assert result.error_type == "invalid_arguments"
    assert json.loads(result.output)["issues"][0]["field"] == "value"
    assert "private-value" not in result.output


@pytest.mark.parametrize(
    "error, expected",
    [
        (ToolError("edit_conflict", "请重新读取文件"), "edit_conflict"),
        (FileNotFoundError("private-value"), "file_not_found"),
        (IsADirectoryError("private-value"), "is_directory"),
        (NotADirectoryError("private-value"), "not_directory"),
        (PermissionError("private-value"), "permission_denied"),
        (UnicodeError("private-value"), "not_text_file"),
        (OSError("private-value"), "io_error"),
        (RuntimeError("private-value"), "execution_error"),
    ],
)
def test_tool_failures_are_normalized_once(error, expected):
    """预期失败和系统异常都返回同一类型，不泄露未知异常详情。"""
    events = []
    registry = ToolRegistry([ProbeTool(events, error)], policy=ObservedPolicy(events))
    result = registry.execute(ToolCall(id="one", name="echo", arguments='{"value":"hello"}'))
    assert events == ["before", "invoke", "after"]
    assert isinstance(result, ToolResult)
    assert not result.ok and result.error_type == expected
    assert "private-value" not in result.output


def test_keyboard_interrupt_is_not_swallowed():
    """用户中断保留给 Runtime 处理，不误报为工具执行失败。"""
    events = []
    registry = ToolRegistry(
        [ProbeTool(events, KeyboardInterrupt())], policy=ObservedPolicy(events)
    )
    with pytest.raises(KeyboardInterrupt):
        registry.execute(ToolCall(id="one", name="echo", arguments='{"value":"hello"}'))
    assert events == ["before", "invoke"]


@pytest.fixture
def task(tmp_path):
    """创建独立任务副本，测试不接触实际项目配置与用户仓库。"""
    source = tmp_path / "source"
    source.mkdir()
    (source / "app.py").write_text("value = 1", encoding="utf-8")
    return create_workspace(source, tmp_path / "runs")


@pytest.mark.parametrize(
    "arguments, expected",
    [
        ("{", "invalid_arguments"),
        ('{"path":"missing.py"}', "file_not_found"),
        ('{"path":"../manifest.json"}', "permission_denied"),
        ('{"path":"app.py"}', None),
    ],
)
def test_task_policy_audits_both_early_rejection_and_execution(task, arguments, expected):
    """输入拒绝、权限拒绝、执行失败与成功都只产生一条完成审计。"""
    rule = PermissionPolicy(task, "review", TaskConfig())
    registry = ToolRegistry([ReadFileTool(task.path)], policy=rule)
    result = registry.execute(ToolCall(id="one", name="read_file", arguments=arguments))
    assert result.error_type == expected
    events = [
        json.loads(line)
        for line in (task.run_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert events == [
        {
            "event": "tool_finished",
            "tool": "read_file",
            "ok": expected is None,
            "error_type": expected,
        }
    ]


@pytest.mark.parametrize("deny", [False, True])
def test_audit_failure_preserves_original_feedback(task, monkeypatch, deny):
    """审计故障不能丢失已有输出或权限拒绝原因，也不能被当作工具成功。"""
    rule = PermissionPolicy(task, "review", TaskConfig())
    registry = ToolRegistry([ReadFileTool(task.path)], policy=rule)

    def failed_record(self, event):
        """模拟审计磁盘不可写，不让异常携带的宿主信息进入模型。"""
        raise OSError("private-value")

    monkeypatch.setattr(type(task), "record", failed_record)
    path = "../manifest.json" if deny else "app.py"
    result = registry.execute(
        ToolCall(id="one", name="read_file", arguments=json.dumps({"path": path}))
    )
    assert not result.ok and result.error_type == "audit_failed"
    assert ("路径越界" if deny else "value = 1") in result.output
    assert "操作可能已经发生" in result.output
    assert "private-value" not in result.output


def test_edit_checks_task_permission_only_once(task, monkeypatch):
    """一次编辑只在前置 Hook 检查任务权限，工具执行时不重复调用策略。"""
    rule = PermissionPolicy(task, "fix", TaskConfig())
    original_check = PermissionPolicy.check_permission
    checks = []

    def counted_permission(self, name, arguments):
        """记录权限检查，重复检查直接报错以暴露工具对策略的残留依赖。"""
        checks.append(name)
        assert len(checks) == 1
        original_check(self, name, arguments)

    monkeypatch.setattr(PermissionPolicy, "check_permission", counted_permission)
    registry = ToolRegistry([EditFileTool(task)], policy=rule)
    result = registry.execute(
        ToolCall(
            id="edit",
            name="edit_file",
            arguments='{"path":"app.py","old_text":"1","new_text":"2"}',
        )
    )
    assert result.ok
    assert checks == ["edit_file"]
    assert (task.path / "app.py").read_text(encoding="utf-8") == "value = 2"
    assert list(task.path.glob(".repoharness-edit-*")) == []
    assert task.original_unchanged()
