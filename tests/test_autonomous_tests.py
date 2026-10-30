"""覆盖自主测试选择的路径边界、命令构造、收集语义和最新补丁验证，全部离线。"""

import json

import pytest
from repoharness.contracts import ModelResponse, ToolCall
from repoharness.execution.config import TaskConfig
from repoharness.execution.config import TestEntry as ConfiguredTest
from repoharness.execution.selection import TestSelection as Selection
from repoharness.execution.selection import selected_entry, validate_targets
from repoharness.fix.schemas import FixInput
from repoharness.fix.session import FixSession
from repoharness.permissions.policy import PermissionPolicy
from repoharness.settings import Settings
from repoharness.tasks.runner import build_task_session
from repoharness.tools.base import ToolError
from repoharness.tools.edit_file import EditFileTool
from repoharness.tools.registry import ToolRegistry
from repoharness.tools.run_tests import RunTestsTool
from repoharness.tools.submit_fix import SubmitFixTool
from repoharness.workspaces.copy_workspace import create_workspace
from tests.fakes import ScriptedModel
from tests.test_day03_execution import FakeCLI, make_runner


@pytest.fixture
def case(tmp_path):
    """公开源码与两个测试位于副本内，配置故意包含不应传给模型的预选测试。"""
    source = tmp_path / "repo"
    (source / "tests").mkdir(parents=True)
    (source / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (source / "tests/test_calc.py").write_text("def test_add(): pass\n", encoding="utf-8")
    (source / "tests/test_other.py").write_text("def test_other(): pass\n", encoding="utf-8")
    (source / "notes.txt").write_text("not a test", encoding="utf-8")
    workspace = create_workspace(source, tmp_path / "runs")
    config = TaskConfig(
        image="offline:testing",
        tests={
            "ORACLE_ENTRY_CANARY": ConfiguredTest(
                argv=("python", "-m", "pytest", "ORACLE_FILE_CANARY.py", "-k", "oracle")
            )
        },
    )
    return workspace, config


def call(name, **arguments):
    """构造走真实 Registry 的工具请求，参数仍按现有协议使用 JSON。"""
    return ToolCall(id=name, name=name, arguments=json.dumps(arguments))


@pytest.mark.parametrize(
    "target",
    [
        "../outside.py",
        "/tmp/test.py",
        "C:/test.py",
        "C:relative.py",
        "-q",
        ".env",
        ".git/config",
        "tests/../../calc.py",
        "tests/*.py",
        "tests/test_calc.py::",
        "tests::test_add",
        "notes.txt",
        "missing.py",
        "tests/test_calc.py\n--help",
    ],
)
def test_invalid_targets_fail_before_any_docker_call(case, monkeypatch, target):
    """越界、选项、私有文件和无效目标不能触发容器或宿主执行。"""
    workspace, config = case
    cli = FakeCLI()
    runner = make_runner(workspace, config, monkeypatch, cli)
    registry = ToolRegistry(
        [RunTestsTool(workspace, runner)], policy=PermissionPolicy(workspace, "fix", config)
    )
    result = registry.execute(call("run_tests", targets=[target]))
    assert not result.ok and result.error_type == "invalid_test_target"
    assert cli.calls == []


def test_symlink_target_cannot_escape(case, tmp_path):
    """工作区内的链接也不能把测试目标导向外部文件。"""
    workspace, _ = case
    outside = tmp_path / "outside.py"
    outside.write_text("pass", encoding="utf-8")
    link = workspace.path / "tests/link.py"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("Windows 未开放符号链接权限")
    with pytest.raises(ToolError, match="工作区"):
        validate_targets(workspace.path, ["tests/link.py"])


def test_selection_replaces_curated_scope_and_preserves_single_argv_item(case, monkeypatch):
    """目标完全由请求决定，配置中的 oracle 文件和过滤条件不会偷偷保留。"""
    workspace, config = case
    target = "tests/test_calc.py::test_add[param with spaces; echo nope]"
    selection = Selection(targets=[target, target])
    result = make_runner(workspace, config, monkeypatch).execute(
        "ORACLE_ENTRY_CANARY", selection=selection
    )
    assert result.ok
    assert result.argv == ["python", "-m", "pytest", "-q", "--", "/work/repo/" + target]
    assert result.selection == selection
    assert "oracle" not in " ".join(result.argv).lower()
    saved = json.loads(open(result.report_path, encoding="utf-8").read())
    assert saved["selection"]["targets"] == [target, target]
    assert workspace.original_unchanged()


def test_default_selection_uses_project_discovery_and_collection_is_separate(case):
    """空目标遵循仓库自身发现设置；收集开关只影响本次请求，不更改固定配置。"""
    workspace, config = case
    original = config.tests["ORACLE_ENTRY_CANARY"]
    assert selected_entry(workspace.path, original, Selection()).argv == (
        "python",
        "-m",
        "pytest",
        "-q",
    )
    collected = selected_entry(
        workspace.path, original, Selection(targets=["tests"], collect_only=True)
    )
    assert collected.argv == (
        "python",
        "-m",
        "pytest",
        "-q",
        "--collect-only",
        "--",
        "/work/repo/tests",
    )
    assert "ORACLE_FILE_CANARY.py" in original.argv


def test_other_framework_supports_defaults_but_not_fake_pytest_filtering(case):
    """非 pytest 框架保持原默认入口，不把 pytest 参数错误附加到其他测试程序。"""
    workspace, _ = case
    entry = ConfiguredTest(argv=("python", "-m", "unittest", "discover"))
    assert selected_entry(workspace.path, entry, Selection()) == entry
    with pytest.raises(ToolError, match="暂不支持"):
        selected_entry(workspace.path, entry, Selection(targets=["tests"]))


def test_collection_does_not_finish_fix_and_submit_runs_selected_latest_patch(case, monkeypatch):
    """收集后不能结束；提交会在编辑后的版本重新执行明确选择的测试，而非沿用收集结果。"""
    workspace, config = case
    runner = make_runner(workspace, config, monkeypatch)
    fix = FixSession(
        workspace,
        config,
        runner,
        issue=FixInput(task_id="add", title="bug", description="repair add"),
    )
    registry = ToolRegistry(
        [RunTestsTool(workspace, runner), EditFileTool(workspace), SubmitFixTool(fix)],
        policy=PermissionPolicy(workspace, "fix", config),
    )
    collect = call("run_tests", targets=["tests/test_calc.py"], collect_only=True)
    observed = registry.execute(collect)
    fix.observe_tool(collect, observed)
    assert observed.ok and fix.validate_completion([]) is not None
    assert registry.execute(
        call("edit_file", path="calc.py", old_text="a - b", new_text="a + b")
    ).ok
    submission = registry.execute(
        call(
            "submit_fix",
            summary="repair",
            changes=["restore sum"],
            targets=["tests/test_calc.py::test_add"],
        )
    )
    assert submission.ok and submission.output["verification_scope"] == "model_selected"
    actual = fix.verification_runs[-1]
    assert actual.workspace_version == workspace.version()
    assert actual.selection.targets == ["tests/test_calc.py::test_add"]
    assert not actual.selection.collect_only and "--collect-only" not in actual.argv
    assert len(list(workspace.run_dir.glob("tested-*.json"))) == 2
    data = json.loads((workspace.run_dir / "fix-result.json").read_text(encoding="utf-8"))
    assert data["verification"]["requested_targets"] == ["tests/test_calc.py::test_add"]
    assert data["correctness_evaluation"] == "not_performed"
    report = (workspace.run_dir / "report.md").read_text(encoding="utf-8")
    assert "tests/test_calc.py::test_add" in report and "仅收集" in report


def test_no_collected_tests_is_not_success(case, monkeypatch):
    """pytest 没找到用例不能当作测试通过或已修复。"""
    workspace, config = case
    runner = make_runner(workspace, config, monkeypatch, FakeCLI(exit_code=5))
    result = runner.execute("ORACLE_ENTRY_CANARY", selection=Selection())
    assert not result.ok and result.error_type == "no_tests_collected"


def test_tool_schema_and_prompt_exclude_curated_entry_and_edit_patterns(
    case, tmp_path, monkeypatch
):
    """模型获得能力描述与工具反馈，而不是私有配置中的入口名、测试定位或编辑模式。"""
    workspace, config = case
    config = config.model_copy(update={"editable_patterns": ("EDIT_PATTERN_CANARY.py",)})
    path = tmp_path / "task.json"
    path.write_text(config.model_dump_json(), encoding="utf-8")
    issue = tmp_path / "issue.json"
    issue.write_text('{"task_id":"add","title":"bug","description":"repair"}', encoding="utf-8")
    model = ScriptedModel([ModelResponse(content="inspect repository")])
    monkeypatch.setattr("repoharness.tasks.runner.ModelClient", lambda **kwargs: model)
    settings = Settings(
        api_key="offline",
        api_format="openai",
        model="scripted",
        base_url="https://example.invalid",
        workspace=workspace.source,
        task_mode="fix",
        task_config_path=path,
        fix_config_path=issue,
        auto_environment=False,
        runs_dir=tmp_path / "work-runs",
    )
    session = build_task_session(settings)
    session.run("开始")
    assert "CANARY" not in repr(model.requests)
    definition = next(
        tool for tool in session.runtime.tools.definitions() if tool.name == "run_tests"
    )
    assert set(definition.parameters["properties"]) == {"targets", "collect_only"}
    assert "entry" not in definition.parameters["properties"]


@pytest.mark.parametrize(
    "arguments",
    [{"argv": ["sh"]}, {"entry": "visible"}, {"targets": "tests"}, {"collect_only": "true"}],
)
def test_uncontrolled_command_and_legacy_entry_parameters_are_rejected(
    case, monkeypatch, arguments
):
    """模型不能通过额外字段或错误类型把结构化测试选择变成任意命令。"""
    workspace, config = case
    cli = FakeCLI()
    runner = make_runner(workspace, config, monkeypatch, cli)
    registry = ToolRegistry(
        [RunTestsTool(workspace, runner)], policy=PermissionPolicy(workspace, "fix", config)
    )
    result = registry.execute(call("run_tests", **arguments))
    assert not result.ok and result.error_type == "invalid_arguments" and not cli.calls
