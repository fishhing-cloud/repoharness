"""验证模式隔离与公共工件，全部使用脚本模型，不调用模型 API 或 Docker。"""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from repoharness import app
from repoharness.context.conversation import Conversation
from repoharness.contracts import ModelResponse, ToolCall
from repoharness.permissions.policy import PermissionPolicy
from repoharness.review.session import ReviewSession
from repoharness.settings import Settings
from repoharness.tools.base import ToolError
from tests.fakes import ScriptedModel


@pytest.fixture
def settings(tmp_path):
    """创建完整的小仓库和审查输入，运行输出保存在原目录之外。"""
    base, head = tmp_path / "base", tmp_path / "head"
    for directory, number in ((base, 1), (head, 2)):
        directory.mkdir()
        (directory / "sample.py").write_text(f"value = {number}\n", encoding="utf-8")
    review = tmp_path / "review.json"
    review.write_text(
        json.dumps({"title": "数值调整", "description": "检查变更", "base_path": str(base)}),
        encoding="utf-8",
    )
    return Settings(
        api_key="canary-api-key-must-not-be-written",
        workspace=head,
        api_format="openai",
        model="scripted-model",
        base_url="https://example.invalid",
        runs_dir=tmp_path / "runs",
        review_config_path=review,
    )


def build(monkeypatch, settings, responses):
    """替换模型构造器，其他应用装配、Loop、权限和文件工具都使用真实代码。"""
    model = ScriptedModel(responses)
    monkeypatch.setattr(app, "ModelClient", lambda **kwargs: model)
    return app.build_runtime(settings), model


def run_dir(runtime):
    """从真实任务权限取得工件目录，确保结果不落入模型可访问的代码副本。"""
    assert isinstance(runtime.tools.policy, PermissionPolicy)
    return runtime.tools.policy.workspace.run_dir


def events(directory):
    """解析每条完整 JSONL，检查运行关联和中间观察结果。"""
    return [
        json.loads(line)
        for line in (directory / "events.jsonl").read_text(encoding="utf-8").splitlines()
    ]


def test_normal_has_only_read_tools_and_never_constructs_docker(settings, monkeypatch):
    """普通查询忽略遗留配置，不装配 Docker、Review、编辑工具或业务提示词。"""

    def forbidden(*args, **kwargs):
        """任何模式误装配都会使测试直接失败。"""
        raise AssertionError("normal must not assemble execution or review")

    monkeypatch.setattr("repoharness.tasks.setup.DockerTestRunner", forbidden)
    monkeypatch.setattr("repoharness.tasks.setup.prepare_review", forbidden)
    settings = replace(settings, task_config_path=Path("missing-config.json"))
    runtime, model = build(monkeypatch, settings, [ModelResponse(content="value 是 2")])
    assert {tool.name for tool in runtime.tools.definitions()} == {
        "list_files",
        "find_files",
        "read_file",
        "search_text",
    }
    assert runtime.completion_validator is None
    for marker in ("get_review_diff", "submit_findings", "Docker", "edit_file", "PR review"):
        assert marker not in runtime.system_prompt
    assert runtime.run("解释 sample.py").status == "completed"
    assert len(model.requests) == 1
    assert not list(run_dir(runtime).glob("review-*"))
    assert not (run_dir(runtime) / "findings.json").exists()
    assert not (run_dir(runtime) / "report.md").exists()


@pytest.mark.parametrize("tool", ["edit_file", "run_tests", "submit_findings"])
def test_normal_policy_denies_non_read_operations_even_if_registered(settings, monkeypatch, tool):
    """不向模型展示工具之外，权限边界也必须拒绝普通模式的非只读操作。"""
    runtime, _ = build(monkeypatch, settings, [])
    with pytest.raises(ToolError, match="normal"):
        runtime.tools.policy.check_permission(tool, {})


@pytest.mark.parametrize("mode", ["review", "fix"])
def test_task_tools_follow_explicit_mode_and_configured_test_entries(
    settings, tmp_path, monkeypatch, mode
):
    """审查不注册编辑，Fix 不注册审查，只有可信入口存在才注册测试。"""
    config = tmp_path / "tests.json"
    config.write_text(
        json.dumps({"tests": {"unit": {"argv": ["python", "-m", "pytest"]}}}),
        encoding="utf-8",
    )
    runtime, _ = build(monkeypatch, replace(settings, task_mode=mode, task_config_path=config), [])
    names = {tool.name for tool in runtime.tools.definitions()}
    assert "run_tests" in names
    assert ("edit_file" in names) == (mode == "fix")
    assert ("submit_findings" in names) == (mode == "review")
    assert isinstance(runtime.completion_validator, ReviewSession) == (mode == "review")


@pytest.mark.parametrize("mode", ["normal", "fix"])
def test_common_artifacts_preserve_multiple_turns_after_context_clear(settings, monkeypatch, mode):
    """最新快照可替换，但逐轮记录和最终回答历史不能因下一轮或 clear 丢失。"""
    runtime, _ = build(
        monkeypatch,
        replace(settings, task_mode=mode),
        [ModelResponse(content="第一轮回答"), ModelResponse(content="第二轮回答")],
    )
    directory = run_dir(runtime)
    assert runtime.run("第一轮问题").status == "completed"
    fresh = Conversation(runtime.system_prompt)
    assert runtime.run("清空后的问题", conversation=fresh).status == "completed"
    assert (directory / "turns/0001.json").exists()
    assert (directory / "turns/0002.json").exists()
    first = json.loads((directory / "turns/0001.json").read_text(encoding="utf-8"))
    latest = json.loads((directory / "run.json").read_text(encoding="utf-8"))
    assert first["final_text"] == "第一轮回答"
    assert latest["final_text"] == "第二轮回答"
    assert [message["role"] for message in latest["messages"]] == ["system", "user", "assistant"]
    result = (directory / "result.md").read_text(encoding="utf-8")
    assert "第一轮回答" in result and "第二轮回答" in result
    assert "审查结论" not in result
    snapshot = json.loads((directory / "session.json").read_text(encoding="utf-8"))
    assert snapshot["turn"] == 2 and snapshot["status"] == "completed"
    assert snapshot["messages"] == latest["messages"]
    assert not (directory / "findings.json").exists()
    assert not (directory / "workspace/events.jsonl").exists()
    assert runtime.tools.policy.workspace.original_unchanged()
    assert any(
        event["event"] == "turn_finished" and event["turn"] == 2 for event in events(directory)
    )
    for path in directory.rglob("*.json"):
        assert settings.api_key not in path.read_text(encoding="utf-8")


def test_failed_tools_and_pairing_are_recorded_before_next_model_call(settings, monkeypatch):
    """失败工具是可修正观察；模型下一轮请求前已保存配对消息和完整错误事件。"""
    runtime, model = build(
        monkeypatch,
        settings,
        [
            ModelResponse(
                tool_calls=[
                    ToolCall(id="missing", name="read_file", arguments='{"path":"missing.py"}')
                ],
                finish_reason="tool_calls",
            ),
            ModelResponse(content="该文件不存在"),
        ],
    )
    directory = run_dir(runtime)
    complete = model.complete

    def inspect(messages, tools):
        """在真实第二次请求入口检查磁盘上的过程记录，而不只检查最终结果。"""
        if len(model.requests) == 1:
            snapshot = json.loads((directory / "session.json").read_text(encoding="utf-8"))
            assert snapshot["phase"] == "tools_finished" and snapshot["status"] == "running"
            assert snapshot["messages"][-1]["tool_call_id"] == "missing"
        return complete(messages, tools)

    monkeypatch.setattr(model, "complete", inspect)
    assert runtime.run("读取不存在的文件").status == "completed"
    observations = [event for event in events(directory) if event["event"] == "tool_observation"]
    assert observations[0]["tool_call_id"] == "missing"
    assert not observations[0]["result"]["ok"]
    assert observations[0]["result"]["error_type"] == "file_not_found"


def test_interrupted_turn_saves_real_status(settings, monkeypatch):
    """用户中断模型调用也保存输入与停止状态，不能伪造成正常完成。"""
    runtime, model = build(monkeypatch, settings, [])

    def interrupted(*args):
        """模拟可捕获的用户中断，不强制杀死进程。"""
        raise KeyboardInterrupt

    monkeypatch.setattr(model, "complete", interrupted)
    assert runtime.run("读取 sample.py").status == "interrupted"
    directory = run_dir(runtime)
    result = json.loads((directory / "run.json").read_text(encoding="utf-8"))
    assert result["status"] == "interrupted"
    assert result["messages"][-1]["content"] == "读取 sample.py"
    assert "interrupted" in (directory / "result.md").read_text(encoding="utf-8")


def test_review_keeps_business_reports_and_also_writes_common_artifacts(settings, monkeypatch):
    """完整审查完成检查保持有效，通用结果与审查专用报告同时落盘。"""

    def call(identifier, name, **arguments):
        """构造正常原生工具参数，不引入 findings 字符串兼容处理。"""
        return ModelResponse(
            finish_reason="tool_calls",
            tool_calls=[ToolCall(id=identifier, name=name, arguments=json.dumps(arguments))],
        )

    runtime, _ = build(
        monkeypatch,
        replace(settings, task_mode="review"),
        [
            call("scope", "get_review_diff"),
            call("diff", "get_review_diff", path="sample.py"),
            call("submit", "submit_findings", summary="未发现确认问题", findings=[]),
            ModelResponse(content="已提交审查结果"),
        ],
    )
    assert runtime.run("审查变更").status == "completed"
    directory = run_dir(runtime)
    for filename in (
        "run-config.json",
        "session.json",
        "run.json",
        "result.md",
        "findings.json",
        "report.md",
        "review-input.json",
    ):
        assert (directory / filename).exists()
    assert (
        json.loads((directory / "findings.json").read_text(encoding="utf-8"))["status"]
        == "completed"
    )
    assert json.loads((directory / "run.json").read_text(encoding="utf-8"))["status"] == "completed"


def test_review_without_input_fails_before_workspace_creation(settings, monkeypatch):
    """直接构造 Settings 也不能绕过装配校验并留下无意义的任务副本。"""
    with pytest.raises(ValueError, match="REPOHARNESS_REVIEW_CONFIG"):
        build(monkeypatch, replace(settings, task_mode="review", review_config_path=None), [])
    assert not settings.runs_dir.exists()


def test_checkpoint_failure_stops_before_model_call_and_returns_artifact_error(
    settings, monkeypatch
):
    """过程目录写入失败必须停止，不能继续请求模型或回显底层敏感异常。"""
    runtime, model = build(monkeypatch, settings, [ModelResponse(content="不会执行")])
    from repoharness.sessions import recorder

    write = recorder.write_json

    def fail_snapshot(path, value):
        """仅模拟过程快照不可写，其他保存路径仍可用。"""
        if path.name == "session.json":
            raise OSError("private-host-detail")
        write(path, value)

    monkeypatch.setattr(recorder, "write_json", fail_snapshot)
    result = runtime.run("解释文件")
    assert result.status == "artifact_error" and not model.requests
    assert "private-host-detail" not in result.error
    assert (
        json.loads((run_dir(runtime) / "run.json").read_text(encoding="utf-8"))["status"]
        == "artifact_error"
    )
