"""验证修复闭环及故障边界，模型和容器执行器都离线替换，不消费 API。"""

import hashlib
import json
from dataclasses import replace

import pytest

from repoharness import app
from repoharness.contracts import ModelResponse, ToolCall, ToolResult
from repoharness.execution.config import TaskConfig
from repoharness.execution.config import TestEntry as ConfiguredTest
from repoharness.execution.docker_runner import DockerTestRunner
from repoharness.execution.result import ExecutionResult
from repoharness.fix.patch import PatchSnapshot
from repoharness.fix.schemas import FixInput, SubmitFixArgs
from repoharness.fix.session import FixSession
from repoharness.permissions.policy import PermissionPolicy
from repoharness.settings import Settings
from repoharness.tools.base import ToolError
from repoharness.tools.edit_file import EditFileTool
from repoharness.tools.git_diff import GitDiffTool
from repoharness.tools.registry import ToolRegistry
from repoharness.tools.submit_fix import SubmitFixTool
from repoharness.workspaces.copy_workspace import create_workspace
from tests.fakes import ScriptedModel


class RecordingRunner(DockerTestRunner):
    """只按预设结果反馈，不执行仓库代码；真实 Docker 由单独演示验收。"""

    def __init__(self, workspace, config, cli=None, *, capture_full_output=False):
        """记录测试绑定的版本，并允许模拟失败、中断和错误版本。"""
        self.workspace = workspace
        self.config = config
        self.runs = []
        self.fail_entry = None
        self.error_type = None
        self.wrong_version = False
        self.mutate = False
        self.cancel = False

    def execute(self, name, *, selection=None):
        """模拟按版本执行的可见测试，失败输出可用于检查下一次模型请求。"""
        if self.cancel:
            raise KeyboardInterrupt
        version = self.workspace.version()
        text = (self.workspace.path / "calc.py").read_text(encoding="utf-8")
        ok = "return a + b" in text and name != self.fail_entry and not self.error_type
        result = ExecutionResult(
            entry=name,
            selection=selection,
            ok=bool(ok),
            exit_code=0 if ok else 1,
            error_type=None if ok else self.error_type or "tests_failed",
            output="2 passed (simulated)" if ok else "AssertionError: add(2, 3) != 5 (simulated)",
            workspace_version="wrong-version" if self.wrong_version else version,
            report_path=str(self.workspace.run_dir / f"fake-{len(self.runs)}.json"),
        )
        self.runs.append(result)
        if self.mutate:
            (self.workspace.path / "calc.py").write_text(
                text + "# external change\n", encoding="utf-8"
            )
        return result


@pytest.fixture
def case(tmp_path):
    """创建含生产代码、固定测试和秘密配置的完整小仓库。"""
    source = tmp_path / "source"
    source.mkdir()
    (source / "calc.py").write_bytes(b"def add(a, b):\n    return a - b\n")
    (source / "tests").mkdir()
    (source / "tests/test_calc.py").write_text("assert add(2, 3) == 5\n", encoding="utf-8")
    (source / ".env").write_text("CANARY=never-copy\n", encoding="utf-8")
    config = TaskConfig(tests={"unit": ConfiguredTest(argv=("python", "-m", "unittest"))})
    workspace = create_workspace(source, tmp_path / "runs")
    runner = RecordingRunner(workspace, config)
    issue = FixInput(task_id="add-001", title="加法错误", description="add 应返回两数之和。")
    fix = FixSession(workspace, config, runner, issue=issue)
    tools = ToolRegistry(
        [EditFileTool(workspace), GitDiffTool("fix", lambda: fix), SubmitFixTool(fix)],
        policy=PermissionPolicy(workspace, "fix", config),
    )
    return workspace, config, runner, fix, tools


def call(identifier, name, **arguments):
    """构造一个真实 ToolCall，保留 Runtime 使用的 JSON 字符串参数约定。"""
    return ToolCall(id=identifier, name=name, arguments=json.dumps(arguments, ensure_ascii=False))


def response(identifier, name, **arguments):
    """构造一轮原生工具调用回复。"""
    return ModelResponse(
        tool_calls=[call(identifier, name, **arguments)], finish_reason="tool_calls"
    )


def edit_correctly(tools):
    """经真实 Registry 和权限 Hook 修改副本，不直接调用生产文件。"""
    result = tools.execute(
        call("edit", "edit_file", path="calc.py", old_text="a - b", new_text="a + b")
    )
    assert result.ok, result


def submission():
    """仅提供说明，不提供测试通过、patch 或版本等由程序决定的字段。"""
    return SubmitFixArgs(summary="修复加法", changes=["恢复 a + b"], unresolved_issues=[])


def submit_call(identifier="submit"):
    """生成固定 schema 的提交参数。"""
    return call(identifier, "submit_fix", **submission().model_dump())


def test_submission_reruns_latest_patch_and_exports_exact_patch(case):
    """先前测试不抵扣完成验证，补丁哈希与落盘字节一致，原目录和测试保持完整。"""
    workspace, _, runner, fix, tools = case
    runner.execute("unit")
    assert not runner.runs[-1].ok
    edit_correctly(tools)
    runner.execute("unit")
    assert runner.runs[-1].ok
    result = tools.execute(submit_call())
    assert result.ok and len(runner.runs) == 3
    assert all(item.workspace_version == workspace.version() for item in runner.runs[-2:])
    patch = (workspace.run_dir / "patch.diff").read_bytes()
    assert b"-    return a - b\n+    return a + b\n" in patch
    data = json.loads((workspace.run_dir / "fix-result.json").read_text(encoding="utf-8"))
    assert data["patch_sha256"] == hashlib.sha256(patch).hexdigest()
    assert data["verification"]["current_patch_verified"]
    assert data["changed_files"][0]["path"] == "calc.py"
    assert data["correctness_evaluation"] == "not_performed"
    assert workspace.original_unchanged() and not (workspace.path / ".env").exists()
    assert (workspace.path / "tests/test_calc.py").read_bytes() == (
        workspace.source / "tests/test_calc.py"
    ).read_bytes()
    assert fix.verified_version == workspace.version()


def test_failed_submit_returns_real_feedback_then_correction_succeeds(case):
    """错误修复先失败，随后正确修改并重提；失败阶段也必须存在可检查的 patch。"""
    workspace, _, runner, fix, tools = case
    bad = tools.execute(
        call("wrong", "edit_file", path="calc.py", old_text="a - b", new_text="a * b")
    )
    assert bad.ok
    rejected = tools.execute(submit_call("bad-submit"))
    assert not rejected.ok and rejected.error_type == "fix_verification_failed"
    assert rejected.output["test_result"]["error_type"] == "tests_failed"
    assert "AssertionError" in rejected.output["test_result"]["output"]
    assert "a * b" in (workspace.run_dir / "patch.diff").read_text(encoding="utf-8")
    assert fix.verified_version is None
    assert tools.execute(
        call("correct", "edit_file", path="calc.py", old_text="a * b", new_text="a + b")
    ).ok
    assert tools.execute(submit_call("good-submit")).ok
    assert fix.attempts == 2 and fix.revision == 1 and len(runner.runs) == 2
    assert "a * b" not in (workspace.run_dir / "patch.diff").read_text(encoding="utf-8")


def test_every_configured_entry_required_including_regression(case):
    """unit 通过而 regression 失败不能完成，不能由模型挑选部分入口充当验收。"""
    workspace, config, _, _, tools = case
    config = config.model_copy(
        update={
            "tests": {
                **config.tests,
                "regression": ConfiguredTest(argv=("python", "-m", "unittest")),
            }
        }
    )
    runner = RecordingRunner(workspace, config)
    runner.fail_entry = "regression"
    issue = FixInput(task_id="add-001", title="加法错误", description="add 应返回两数之和。")
    fix = FixSession(workspace, config, runner, issue=issue)
    edit_correctly(tools)
    with pytest.raises(ToolError, match="regression"):
        fix.submit(submission())
    assert [item.entry for item in runner.runs] == ["unit", "regression"]
    assert not json.loads((workspace.run_dir / "fix-result.json").read_text(encoding="utf-8"))[
        "verification"
    ]["current_patch_verified"]


@pytest.mark.parametrize("change", ["edit", "test_failure", "failed_submit", "invalid_submit"])
def test_old_submission_cannot_prove_completion_after_changes_or_failure(case, change):
    """旧成功记录不能覆盖后续修改、真实测试失败或更晚的无效提交。"""
    workspace, _, runner, fix, tools = case
    edit_correctly(tools)
    submit = submit_call("good")
    accepted = tools.execute(submit)
    from repoharness.contracts import Message

    messages = [
        Message(role="assistant", tool_calls=[submit]),
        Message(
            role="tool",
            tool_call_id=submit.id,
            content=accepted,
        ),
    ]
    assert fix.validate_completion(messages) is None
    if change == "edit":
        assert tools.execute(
            call("later", "edit_file", path="calc.py", old_text="a + b", new_text="a + b + 0")
        ).ok
    elif change == "test_failure":
        runner.fail_entry = "unit"
        result = runner.execute("unit")
        fix.observe_tool(
            call("test", "run_tests", targets=[]),
            ToolResult(ok=False, output=result.model_dump(mode="json"), error_type="tests_failed"),
        )
    else:
        runner.fail_entry = "unit"
        latest = (
            submit_call("latest")
            if change == "failed_submit"
            else call("latest", "submit_fix", summary="invalid")
        )
        rejected = tools.execute(latest)
        messages.extend(
            [
                Message(role="assistant", tool_calls=[latest]),
                Message(
                    role="tool",
                    tool_call_id=latest.id,
                    content=rejected,
                ),
            ]
        )
    assert fix.validate_completion(messages) is not None


@pytest.mark.parametrize(
    "kind", ["none", "missing_tests", "protected", "new_file", "deleted", "source_changed"]
)
def test_unverifiable_or_out_of_scope_changes_are_rejected(case, kind):
    """无补丁、未配置测试、改测试和外部改动都不能变成修复成功。"""
    workspace, _, runner, fix, tools = case
    expected = "no_changes"
    if kind != "none":
        if kind == "missing_tests":
            fix = FixSession(workspace, TaskConfig(), None, issue=fix.issue)
            expected = "missing_test_configuration"
        edit_correctly(tools)
        if kind == "protected":
            (workspace.path / "tests/test_calc.py").write_text("pass\n", encoding="utf-8")
            expected = "invalid_patch"
        elif kind == "new_file":
            (workspace.path / "new.py").write_text("x = 1\n", encoding="utf-8")
            expected = "invalid_patch"
        elif kind == "deleted":
            (workspace.path / "calc.py").unlink()
            expected = "invalid_patch"
        elif kind == "source_changed":
            (workspace.source / "calc.py").write_text("external = True\n", encoding="utf-8")
            expected = "source_changed"
    with pytest.raises(ToolError) as error:
        fix.submit(submission())
    assert error.value.error_type == expected
    assert not runner.runs
    data = json.loads((workspace.run_dir / "fix-result.json").read_text(encoding="utf-8"))
    assert not data["verification"]["current_patch_verified"]


@pytest.mark.parametrize("kind", ["wrong_version", "mutate", "docker_unavailable", "test_timeout"])
def test_stale_and_environment_failure_never_count_as_verified(case, kind):
    """测试必须针对同一补丁，Docker 或超时失败不能当成代码正确。"""
    _, _, runner, fix, tools = case
    edit_correctly(tools)
    if kind == "wrong_version":
        runner.wrong_version = True
    elif kind == "mutate":
        runner.mutate = True
    else:
        runner.error_type = kind
    rejected = tools.execute(submit_call())
    assert not rejected.ok and fix.verified_version is None
    assert rejected.error_type in {"stale_test_result", "fix_verification_failed"}
    assert fix.verification_runs


def test_scope_hook_and_argument_validation_prevent_work(case):
    """编辑测试被前置 Hook 拒绝；提交参数错误不触发任何容器执行。"""
    _, _, runner, _, tools = case
    denied = tools.execute(
        call(
            "test-edit",
            "edit_file",
            path="tests/test_calc.py",
            old_text="assert",
            new_text="pass #",
        )
    )
    assert not denied.ok and denied.error_type == "permission_denied"
    malformed = tools.execute(call("bad", "submit_fix", summary="bad", changes="not-an-array"))
    assert malformed.error_type == "invalid_arguments" and not runner.runs
    ambiguous = tools.execute(
        call("ambiguous", "edit_file", path="calc.py", old_text="a", new_text="b")
    )
    assert ambiguous.error_type == "edit_ambiguous"


def test_diff_uses_initial_snapshot_and_supports_pagination(case):
    """多次编辑累计成为初始到最终的补丁，分页不丢字节，不能读取副本外文件。"""
    _, _, _, fix, tools = case
    edit_correctly(tools)
    assert tools.execute(
        call("second", "edit_file", path="calc.py", old_text="a + b", new_text="a + b + 0")
    ).ok
    full = fix.get_diff(max_chars=32000)
    assert "-    return a - b" in full["diff"] and "+    return a + b + 0" in full["diff"]
    chunks, offset = [], 0
    while True:
        page = fix.get_diff(path="calc.py", offset=offset, max_chars=7)
        chunks.append(page["diff"])
        if page["next_offset"] is None:
            break
        offset = page["next_offset"]
    assert "".join(chunks) == full["diff"]
    assert not tools.execute(call("escape", "git_diff", path="../manifest.json")).ok


@pytest.mark.parametrize(
    "before,after",
    [(b"x=1", b"x=2"), (b"x=1\r\n", b"x=2\r\n"), (b"x=1\n", b"x=2")],
    ids=["no-eof", "crlf", "remove-eof"],
)
@pytest.mark.parametrize("name", ["space name.py", "示例 file.py"])
def test_patch_preserves_line_endings_and_missing_eof(tmp_path, before, after, name):
    """可应用的补丁必须保留原行尾和无末尾换行标记，避免只展示正确却无法复现。"""
    from repoharness.evaluation.patches import apply_patch

    source = tmp_path / "original"
    source.mkdir()
    (source / name).write_bytes(before)
    workspace = create_workspace(source, tmp_path / "runs")
    snapshot = PatchSnapshot(workspace, TaskConfig())
    (workspace.path / name).write_bytes(after)
    result = snapshot.build()
    patch = result.text
    assert patch.startswith("diff --git ")
    assert patch == workspace.versions.git.diff(
        result.base_version, result.workspace_version, path=name
    )
    if not before.endswith(b"\n") or not after.endswith(b"\n"):
        assert "\\ No newline at end of file" in patch
    if b"\r\n" in after:
        assert "+x=2\r\n" in patch
    check = tmp_path / "verification"
    check.mkdir()
    (check / name).write_bytes(before)
    assert apply_patch(check, patch, TaskConfig()) == [name]
    assert (check / name).read_bytes() == after
    assert (source / name).read_bytes() == before


@pytest.mark.parametrize("content", [b"bad = \xff\n", b"bad = \x00\n"])
def test_native_git_diff_does_not_bypass_text_patch_constraints(case, content):
    """改用 Git 后仍拒绝非 UTF-8 与二进制代码，不能凭 Git 能生成差异就提交成功。"""
    workspace, _, runner, fix, _ = case
    (workspace.path / "calc.py").write_bytes(content)
    patch = fix.snapshot.build()
    assert patch.violations and not patch.text
    with pytest.raises(ToolError) as caught:
        fix.submit(submission())
    assert caught.value.error_type == "invalid_patch" and not runner.runs


def build_runtime(monkeypatch, tmp_path, case, responses, **overrides):
    """通过真实应用工厂组装 Fix，替换出站模型和容器调用。"""
    workspace, config, _, _, _ = case
    config_file = tmp_path / "task.json"
    config_file.write_text(config.model_dump_json(), encoding="utf-8")
    issue_file = tmp_path / "issue.json"
    issue_file.write_text(
        FixInput(
            task_id="add-001", title="加法错误", description="add 应返回两数之和。"
        ).model_dump_json(),
        encoding="utf-8",
    )
    settings = Settings(
        api_key="offline-never-transmit",
        api_format="openai",
        model="scripted-model",
        base_url="https://example.invalid",
        workspace=workspace.source,
        task_mode="fix",
        task_config_path=config_file,
        fix_config_path=issue_file,
        runs_dir=tmp_path / "app-runs",
    )
    settings = replace(settings, **overrides)
    model = ScriptedModel(responses)
    monkeypatch.setattr("repoharness.tasks.runner.ModelClient", lambda **kwargs: model)
    monkeypatch.setattr("repoharness.tasks.setup.DockerTestRunner", RecordingRunner)
    return app.build_runtime(settings), model


def test_shared_loop_rejects_premature_completion_and_repairs_failed_submission(
    monkeypatch, tmp_path, case
):
    """真实 Loop 按失败→修改→提交重测→完成运行，下一轮能读到明确测试反馈。"""
    runtime, model = build_runtime(
        monkeypatch,
        tmp_path,
        case,
        [
            ModelResponse(content="已经完成"),
            response("bad-edit", "edit_file", path="calc.py", old_text="a - b", new_text="a * b"),
            ModelResponse(tool_calls=[submit_call("bad-submit")], finish_reason="tool_calls"),
            response("correct", "edit_file", path="calc.py", old_text="a * b", new_text="a + b"),
            ModelResponse(tool_calls=[submit_call("good-submit")], finish_reason="tool_calls"),
            ModelResponse(content="已修复并通过可见测试"),
        ],
    )
    result = runtime.run("修复 add 函数应返回两数之和的问题")
    assert result.status == "completed"
    fix = runtime.completion_validator
    assert isinstance(fix, FixSession)
    assert len(fix.verification_runs) == 2 and fix.attempts == 2
    assert any("完成校验未通过" in m.content for m in model.requests[1][0] if m.role == "user")
    feedback = next(
        m.content for m in reversed(model.requests[3][0]) if m.role == "tool"
    ).model_dump(mode="json")
    assert not feedback["ok"] and "AssertionError" in feedback["output"]["test_result"]["output"]
    for name in (
        "patch.diff",
        "report.md",
        "fix-result.json",
        "run.json",
        "session.json",
        "events.jsonl",
        "result.md",
    ):
        assert (fix.run_dir / name).exists()
    assert fix.workspace.original_unchanged()
    assert not (fix.run_dir / "findings.json").exists()
    assert not (fix.run_dir / "review-input.json").exists()


@pytest.mark.parametrize("stop", ["round_limit", "tool_limit", "model_error", "interrupted"])
def test_incomplete_runtime_still_saves_patch_and_truthful_status(
    monkeypatch, tmp_path, case, stop
):
    """预算、API 和用户中断均保留已有修改，绝不能把中途停止写成完成。"""
    actions = [response("edit", "edit_file", path="calc.py", old_text="a - b", new_text="a + b")]
    overrides = {"max_rounds": 1} if stop == "round_limit" else {}
    if stop == "tool_limit":
        overrides["max_tool_calls"] = 1
        actions.append(response("diff", "git_diff"))
    runtime, model = build_runtime(monkeypatch, tmp_path, case, actions, **overrides)
    if stop == "interrupted":
        complete = model.complete

        def interrupt(messages, tools):
            """完成第一次编辑后模拟用户取消下一次模型请求。"""
            if model.requests:
                raise KeyboardInterrupt
            return complete(messages, tools)

        monkeypatch.setattr(model, "complete", interrupt)
    result = runtime.run("修复加法")
    assert result.status == stop
    fix = runtime.completion_validator
    data = json.loads((fix.run_dir / "fix-result.json").read_text(encoding="utf-8"))
    assert data["status"] == stop and not data["verification"]["current_patch_verified"]
    assert "+    return a + b" in (fix.run_dir / "patch.diff").read_text(encoding="utf-8")
    assert fix.workspace.original_unchanged()


def test_cancel_during_submit_preserves_unverified_patch(case):
    """提交内运行测试时取消，也要保留补丁并通过 Loop 已有的取消路径结束。"""
    workspace, _, runner, fix, tools = case
    edit_correctly(tools)
    runner.cancel = True
    with pytest.raises(KeyboardInterrupt):
        tools.execute(submit_call())
    data = json.loads((workspace.run_dir / "fix-result.json").read_text(encoding="utf-8"))
    assert data["status"] == "interrupted" and not data["verification"]["current_patch_verified"]
    assert (workspace.run_dir / "patch.diff").stat().st_size > 0


@pytest.mark.parametrize("mode", ["normal", "review"])
def test_fix_tools_cannot_be_used_from_other_modes(case, mode):
    """即使误注册，权限 Hook 也不向其他模式开放修复提交。"""
    workspace, config, _, fix, _ = case
    policy = PermissionPolicy(workspace, mode, config)
    tools = ToolRegistry(
        [GitDiffTool("fix", lambda: fix), SubmitFixTool(fix)],
        policy=policy,
    )
    for name in ("submit_fix", "git_diff"):
        assert tools.execute(call("cross-mode", name)).error_type == "permission_denied"


def test_change_between_completion_and_finish_cannot_save_success(case):
    """完成检查后的外部编辑也不能写出 completed，报告保留最新但未验证的补丁。"""
    from repoharness.contracts import RunResult

    workspace, _, _, fix, tools = case
    edit_correctly(tools)
    assert tools.execute(submit_call()).ok
    (workspace.path / "calc.py").write_text(
        "def add(a, b):\n    return a + b + 0\n", encoding="utf-8"
    )
    result = RunResult(status="completed")
    fix.finish(result)
    assert result.status == "validation_failed"
    data = json.loads((workspace.run_dir / "fix-result.json").read_text(encoding="utf-8"))
    assert not data["verification"]["current_patch_verified"]
