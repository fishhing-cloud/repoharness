"""验证三种工作模式的按需环境与独立评分边界，全部离线。"""

import json
import os

import pytest

from repoharness import app
from repoharness.contracts import ModelResponse, ToolCall
from repoharness.environments.manager import EnvironmentManager, PreparedEnvironment
from repoharness.environments.schemas import EnvironmentError
from repoharness.evaluation.fix import FixEvaluator
from repoharness.execution.docker_runner import DockerTestRunner
from repoharness.execution.result import ExecutionResult
from repoharness.settings import Settings, load_model_settings, load_settings
from repoharness.tasks.runner import build_task_session
from tests.fakes import ScriptedModel


def configuration(tmp_path, mode="fix"):
    """构造普通仓库，没有数据集 image 或环境提交字段。"""
    source = tmp_path / "source"
    source.mkdir()
    (source / "code.py").write_bytes(b"value = 0\n")
    issue = tmp_path / "issue.json"
    issue.write_text(
        json.dumps({"task_id": "example", "title": "bug", "description": "value wrong"})
    )
    base = tmp_path / "base"
    base.mkdir()
    (base / "code.py").write_bytes(b"value = 1\n")
    review = tmp_path / "review.json"
    review.write_text(
        json.dumps({"title": "example", "description": "check", "base_path": str(base)})
    )
    return Settings(
        api_key="offline-canary",
        workspace=source,
        api_format="openai",
        model="fake",
        base_url="https://example.invalid",
        task_mode=mode,
        fix_config_path=issue,
        review_config_path=review,
        runs_dir=tmp_path / "runs",
        max_completion_corrections=0,
    )


@pytest.mark.parametrize("mode", ["normal", "review", "fix"])
def test_static_work_never_prepares_or_evaluates(tmp_path, monkeypatch, mode):
    """遗留评测环境变量不影响工作；纯阅读不触发网络、Docker 或隐藏测试。"""
    settings = configuration(tmp_path, mode)
    model = ScriptedModel([ModelResponse(content="解释代码")])
    monkeypatch.setattr("repoharness.tasks.runner.ModelClient", lambda **kwargs: model)
    monkeypatch.setenv("REPOHARNESS_EVAL_TASK", str(tmp_path / "private-canary"))

    def forbidden(*args, **kwargs):
        raise AssertionError("static work must not prepare or evaluate")

    monkeypatch.setattr(EnvironmentManager, "prepare", forbidden)
    monkeypatch.setattr(FixEvaluator, "evaluate", forbidden)
    runtime = app.build_runtime(settings)
    runtime.run("解释代码")
    directory = runtime.tools.policy.workspace.run_dir
    saved = json.loads((directory / "run-config.json").read_text(encoding="utf-8"))
    assert saved["origin"] == "work" and "evaluation_task" not in saved
    assert "offline-canary" not in repr(saved)
    assert not (directory / "evaluation").exists()
    assert json.loads((directory / "environment.json").read_text())["status"] == "not_requested"
    if mode == "normal":
        assert "run_tests" not in {tool.name for tool in runtime.tools.definitions()}


@pytest.mark.parametrize("mode", ["review", "fix"])
def test_prepare_on_execution_reuse_and_dependency_invalidation(tmp_path, monkeypatch, mode):
    """执行时准备，生产文件编辑复用环境，依赖声明变化后重新准备。"""
    calls = []

    def prepare(manager, workspace, config, hint):
        calls.append(workspace.version())
        return PreparedEnvironment(
            config.model_copy(update={"image": f"prepared:{len(calls)}"}),
            workspace.run_dir / "environment.json",
            False,
        )

    def execute(runner, entry, *, selection=None):
        return ExecutionResult(
            entry=entry,
            selection=selection,
            ok=True,
            exit_code=0,
            workspace_version=runner.workspace.version(),
        )

    monkeypatch.setattr(EnvironmentManager, "prepare", prepare)
    monkeypatch.setattr(DockerTestRunner, "execute", execute)
    model = ScriptedModel(
        [
            ModelResponse(
                tool_calls=[ToolCall(id="test", name="run_tests", arguments='{"targets":[]}')],
                finish_reason="tool_calls",
            ),
            ModelResponse(content="结束"),
        ]
    )
    monkeypatch.setattr("repoharness.tasks.runner.ModelClient", lambda **kwargs: model)
    session = build_task_session(configuration(tmp_path, mode))
    assert not calls
    artifact = session.run("测试")
    assert len(calls) == 1
    (session.workspace.path / "code.py").write_bytes(b"value = 2\n")
    assert session.runtime.tools.execute(
        ToolCall(id="again", name="run_tests", arguments='{"targets":[]}')
    ).ok
    assert len(calls) == 1
    (session.workspace.path / "requirements.txt").write_bytes(b"example-package==1\n")
    session.prepare_environment()
    assert len(calls) == 2
    saved = json.loads((artifact.run_dir / "run-config.json").read_text(encoding="utf-8"))
    assert saved["execution"]["image"] == "prepared:2"
    records = [
        json.loads(line)
        for line in (artifact.run_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    ready = next(item for item in records if item["event"] == "environment_ready")
    assert ready["turn"] == 1 and ready["round"] == 1
    assert session.workspace.original_unchanged()


def test_preparation_failure_returns_tool_feedback(tmp_path, monkeypatch):
    """环境失败可被模型观察，主循环继续，错误类别和工件都保存。"""

    def fail(*args, **kwargs):
        raise EnvironmentError("environment_build_failed", "build failed")

    monkeypatch.setattr(EnvironmentManager, "prepare", fail)
    model = ScriptedModel(
        [
            ModelResponse(
                tool_calls=[ToolCall(id="test", name="run_tests", arguments='{"targets":[]}')],
                finish_reason="tool_calls",
            ),
            ModelResponse(content="环境未就绪"),
        ]
    )
    monkeypatch.setattr("repoharness.tasks.runner.ModelClient", lambda **kwargs: model)
    session = build_task_session(configuration(tmp_path))
    artifact = session.run("测试")
    observation = next(m.content for m in reversed(model.requests[1][0]) if m.role == "tool")
    assert not observation.ok and observation.error_type == "environment_build_failed"
    assert artifact.result.status == "validation_failed"
    assert json.loads(session.environment.report.read_text())["status"] == "failed"


def test_bad_issue_stops_before_model_or_environment(tmp_path, monkeypatch):
    """错误输入在任何出站操作前拒绝。"""
    settings = configuration(tmp_path)
    settings.fix_config_path.write_text("{broken")

    def forbidden(*args, **kwargs):
        raise AssertionError("invalid issue must stop first")

    monkeypatch.setattr("repoharness.tasks.runner.ModelClient", forbidden)
    monkeypatch.setattr(EnvironmentManager, "prepare", forbidden)
    with pytest.raises(ValueError, match="Fix 输入"):
        app.build_runtime(settings)


def test_model_configuration_is_independent_from_work(tmp_path, monkeypatch):
    """评测读取模型设置不要求日常工作仓库、模式和 Issue 有效。"""
    for name in list(os.environ):
        if name.startswith("REPOHARNESS_"):
            monkeypatch.delenv(name, raising=False)
    (tmp_path / ".env").write_text(
        "REPOHARNESS_API_FORMAT=openai\nREPOHARNESS_API_KEY=offline\nREPOHARNESS_MODEL=fake\nREPOHARNESS_BASE_URL=https://example.invalid\nREPOHARNESS_TASK_MODE=review\nREPOHARNESS_WORKSPACE=missing\n"
    )
    assert load_model_settings(tmp_path).model == "fake"
    with pytest.raises(ValueError, match="WORKSPACE"):
        load_settings(tmp_path)
