"""环境失败只放宽提交，不伪造测试通过，也不放宽补丁及版本边界。"""

import json

import pytest

from repoharness.contracts import Message
from repoharness.execution.result import ExecutionResult
from tests.test_fix import call, edit_correctly, submit_call
from tests.test_fix import case as case


def environment_result(workspace, entry="unit", **kwargs):
    """构造可信执行器的环境失败，明确没有真实测试退出码。"""
    return ExecutionResult(
        entry=entry,
        workspace_version=workspace.version(),
        ok=False,
        error_type="environment_build_failed",
        output="environment unavailable",
        **kwargs,
    )


def test_environment_failure_can_submit_but_never_verifies(case, monkeypatch):
    """最新补丁可以完成交付，报告和运行时保持未验证，之后编辑仍需重新提交。"""
    workspace, _, runner, fix, tools = case
    edit_correctly(tools)
    monkeypatch.setattr(runner, "execute", lambda entry, **kw: environment_result(workspace, entry))
    invocation = submit_call()
    result = tools.execute(invocation)
    assert result.ok and result.output["accepted"]
    assert not result.output["tests_passed"] and result.output["verified_entries"] == []
    assert result.output["verification_status"] == "environment_blocked"
    assert fix.verified_version is None and fix.status == "submitted_unverified"
    from repoharness.context.state import TaskContextState

    state = TaskContextState("fix", {"workspace_version": workspace.version()})
    state.observe(invocation, result)
    assert not state.snapshot()["current_version_submission_verified"]
    assert state.snapshot()["phase"] == "finalize_unverified"
    messages = [
        Message(role="assistant", tool_calls=[invocation]),
        Message(role="tool", tool_call_id=invocation.id, content=result),
    ]
    assert fix.validate_completion(messages) is None
    from repoharness.contracts import RunResult

    fix.finish(RunResult(status="completed", rounds=1, tool_counts=1))
    report = json.loads((workspace.run_dir / "fix-result.json").read_text(encoding="utf-8"))
    assert not report["verification"]["current_patch_verified"]
    assert report["status"] == "submitted_unverified"
    assert "测试未验证" in (workspace.run_dir / "report.md").read_text(encoding="utf-8")
    tools.execute(call("edit2", "edit_file", path="calc.py", old_text="a + b", new_text="a * b"))
    assert fix.validate_completion(messages) is not None


@pytest.mark.parametrize(
    "error,exit_code",
    [
        ("tests_failed", 1),
        ("test_timeout", None),
        ("test_oom", None),
        ("no_tests_collected", 5),
        ("environment_build_failed", 1),
    ],
)
def test_actual_test_failures_still_rejected(case, monkeypatch, error, exit_code):
    """不允许把真实测试失败或已有退出码的结果包装成可提交环境错误。"""
    workspace, _, runner, fix, tools = case
    edit_correctly(tools)
    monkeypatch.setattr(
        runner,
        "execute",
        lambda entry, **kw: ExecutionResult(
            entry=entry,
            workspace_version=workspace.version(),
            error_type=error,
            exit_code=exit_code,
        ),
    )
    result = tools.execute(submit_call())
    assert not result.ok and result.error_type == "fix_verification_failed"
    assert fix.accepted_version is None


def test_wrong_version_and_unsafe_patch_not_relaxed(case, monkeypatch):
    """即使故障类型是环境问题，其他版本和测试文件修改也不得被接受。"""
    workspace, _, runner, _, tools = case
    edit_correctly(tools)

    def wrong(entry, **kwargs):
        result = environment_result(workspace, entry)
        result.workspace_version = "f" * 40
        return result

    monkeypatch.setattr(runner, "execute", wrong)
    assert tools.execute(submit_call()).error_type == "stale_test_result"
    (workspace.path / "tests/test_calc.py").write_text("assert True\n")
    assert tools.execute(submit_call()).error_type == "invalid_patch"


def test_environment_blocker_does_not_hide_later_test_failure(case, monkeypatch):
    """一个入口环境失败、另一个入口断言失败时仍拒绝，不输出已提交的报告提示。"""
    workspace, config, runner, fix, tools = case
    edit_correctly(tools)
    config.tests["regression"] = config.tests["unit"].model_copy()

    def mixed(entry, **kwargs):
        """分别返回环境阻塞与真正失败的测试退出码。"""
        if entry == "unit":
            return environment_result(workspace, entry)
        return ExecutionResult(
            entry=entry,
            workspace_version=workspace.version(),
            error_type="tests_failed",
            exit_code=1,
        )

    monkeypatch.setattr(runner, "execute", mixed)
    assert not tools.execute(submit_call()).ok
    assert fix.accepted_version is None
    assert "补丁已提交，但环境准备失败" not in (workspace.run_dir / "report.md").read_text(
        encoding="utf-8"
    )
