"""验证工作装配、记录器、评测配置与流式日志接线，全部离线。"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from repoharness.context.schemas import ContextConfig
from repoharness.contracts import ModelResponse, ToolCall
from repoharness.evaluation.config import BenchmarkConfig
from repoharness.execution.config import TaskConfig
from repoharness.execution.docker_runner import DockerTestRunner
from repoharness.settings import Settings, load_settings
from repoharness.tasks.runner import build_task_session
from repoharness.workspaces.copy_workspace import create_workspace
from tests.fakes import ScriptedModel
from tests.test_day03_execution import FakeCLI


def settings_for(tmp_path):
    """创建有长文件的小仓库，工作工件在仓库外，模型连接由测试替换。"""
    source = tmp_path / "source"
    source.mkdir()
    (source / "module.py").write_text("value = 1\n" * 2000, encoding="utf-8")
    return Settings(
        api_key="offline-canary",
        workspace=source,
        api_format="openai",
        model="fake",
        base_url="https://example.invalid",
        runs_dir=tmp_path / "runs",
        auto_environment=False,
    )


def test_work_records_full_result_and_context_events(tmp_path, monkeypatch):
    """真实装配中预览与原文分开，正常模式支持回读而不装配写入工具。"""
    settings = settings_for(tmp_path)
    model = ScriptedModel(
        [
            ModelResponse(
                tool_calls=[
                    ToolCall(
                        id="read",
                        name="read_file",
                        arguments='{"file_path":"module.py","max_chars":30000}',
                    )
                ],
                finish_reason="tool_calls",
            ),
            ModelResponse(
                tool_calls=[
                    ToolCall(
                        id="recover",
                        name="read_tool_result",
                        arguments='{"result_id":"tool-result-001","max_chars":80}',
                    )
                ],
                finish_reason="tool_calls",
            ),
            ModelResponse(content="done"),
        ]
    )
    monkeypatch.setattr("repoharness.tasks.runner.ModelClient", lambda **kwargs: model)
    session = build_task_session(settings)
    artifact = session.run("read")
    assert artifact.result.status == "completed"
    # 回读必须成功，防止装配时创建第二个存储导致刚归档的结果 ID 丢失。
    assert artifact.result.tool_success_count == 2
    assert artifact.result.context_metrics.reread_calls == 1
    assert "read_tool_result" in {t.name for t in session.runtime.tools.definitions()}
    assert "edit_file" not in {t.name for t in session.runtime.tools.definitions()}
    last_tool = next(m for m in reversed(model.requests[1][0]) if m.role == "tool")
    assert last_tool.content.output["omitted"]
    run = json.loads((artifact.run_dir / "run.json").read_text(encoding="utf-8"))
    tool = next(m for m in run["messages"] if m["role"] == "tool")
    assert isinstance(tool["content"]["output"], str)
    assert len(tool["content"]["output"]) > 12000
    events = [json.loads(x) for x in (artifact.run_dir / "events.jsonl").read_text().splitlines()]
    prepared = [e for e in events if e["event"] == "context_prepared"]
    assert [e["round"] for e in prepared] == [1, 2, 3]
    assert prepared[1]["prepared_wire_bytes"] < prepared[1]["original_wire_bytes"]
    assert (artifact.run_dir / "tool-results/index.json").is_file()
    config = json.loads((artifact.run_dir / "run-config.json").read_text())
    assert config["context"]["tool_result_chars"] == 6000
    assert "offline-canary" not in json.dumps(config)
    assert session.workspace.original_unchanged()


def test_benchmark_always_uses_context_and_rejects_disable_flags(tmp_path):
    """评测与工作入口共享固定策略；失效的关闭字段不能悄悄形成对照组。"""
    from pydantic import ValidationError

    values = dict(dataset_dir=tmp_path, output_dir=tmp_path / "runs", task_ids=["task-1"])
    assert BenchmarkConfig(**values).context.history_trigger_tokens == 48000
    for obsolete in ("enabled", "layered", "history_soft_ratio"):
        with pytest.raises(ValidationError):
            BenchmarkConfig(**values, context={obsolete: False})


def test_work_env_can_override_budget_without_exposing_credentials(tmp_path, monkeypatch):
    """可在.env调整整体预算与单条阈值，不需要更改主程序或命令行。"""
    for name in list(__import__("os").environ):
        if name.startswith("REPOHARNESS_"):
            monkeypatch.delenv(name)
    (tmp_path / ".env").write_text(
        "REPOHARNESS_API_KEY=offline\nREPOHARNESS_API_FORMAT=openai\n"
        "REPOHARNESS_MODEL=fake\nREPOHARNESS_BASE_URL=https://example.invalid\n"
        "REPOHARNESS_CONTEXT_MAX_INPUT_TOKENS=64000\nREPOHARNESS_MODEL_CONTEXT_TOKENS=100000\n"
        "REPOHARNESS_CONTEXT_HISTORY_TRIGGER_TOKENS=32000\n"
        "REPOHARNESS_TOOL_RESULT_CHARS=10000\nREPOHARNESS_TEST_RESULT_CHARS=5000\n",
        encoding="utf-8",
    )
    loaded = load_settings(tmp_path)
    assert loaded.context.history_trigger_tokens == 32000
    assert loaded.context.max_input_tokens == 64000
    assert loaded.context.test_result_chars == 5000
    assert loaded.context.input_limit(loaded.max_output_tokens) == 64000
    assert "offline" not in repr(loaded)


def test_docker_runner_saves_actual_stream_and_keeps_summary_bounded(tmp_path, monkeypatch):
    """仅替换Docker元数据与附着命令，真实本地管道验证日志接线，不宣称隔离验收。"""
    settings = settings_for(tmp_path)
    workspace = create_workspace(settings.workspace, settings.runs_dir)
    config = TaskConfig.model_validate({"tests": {"unit": {"argv": ["python", "-m", "unittest"]}}})
    runner = DockerTestRunner(workspace, config, FakeCLI(), capture_full_output=True)
    popen = subprocess.Popen
    script = "import sys; sys.stdout.write('BEGIN\\n' + 'x'*150000 + '\\nEND\\n')"

    def docker_output(arguments, *args, **kwargs):
        """只替换容器附着进程，保留版本核验实际使用的 Git 子进程。"""
        command = [sys.executable, "-c", script] if arguments[0] == "docker" else arguments
        return popen(command, *args, **kwargs)

    monkeypatch.setattr("repoharness.execution.docker_runner.subprocess.Popen", docker_output)
    result = runner.execute("unit")
    assert result.ok and result.output_truncated and not result.output_log_truncated
    raw = Path(result.output_log).read_text()
    assert raw.startswith("BEGIN") and len(raw) > 150000 and raw.endswith("END\n")
    assert len(result.output) == 64000
    recorded = json.loads(Path(result.report_path).read_text())
    assert recorded["output_saved_bytes"] == recorded["output_bytes"]
    assert not list(workspace.run_dir.glob("*-spec.json"))
    assert workspace.original_unchanged()


def test_context_statistics_survive_independent_summary(tmp_path):
    """上下文统计进入汇总，但估算输入不覆盖API实际usage。"""
    from repoharness.evaluation.reporting import save_summary

    row = {
        "task_id": "example",
        "repeat": 1,
        "status": "resolved",
        "resolved": True,
        "runtime_status": "completed",
        "model_rounds": 2,
        "tool_calls": 1,
        "tool_success_count": 1,
        "usage": {"input_tokens": 100, "output_tokens": 10},
        "context_metrics": {
            "requests_prepared": 2,
            "persisted_results": 1,
            "previewed_results": 1,
            "reread_calls": 0,
            "budget_exceeded": 0,
            "peak_estimated_input_tokens": 200,
        },
    }
    summary = save_summary(tmp_path, "run", [row], 1)
    assert summary["context_metrics"]["previewed_results"] == 1
    assert summary["usage"]["input_tokens"]["known_total"] == 100
    assert "peak_estimated_input_tokens" in (tmp_path / "summary.md").read_text(encoding="utf-8")


@pytest.mark.skipif(
    os.environ.get("REPOHARNESS_RUN_DOCKER_TESTS") != "1",
    reason="显式开启后验证真实Docker日志流、超时、OOM和磁盘限额",
)
@pytest.mark.parametrize("case", ["middle", "quota", "timeout", "oom"])
def test_real_docker_output_capture(tmp_path, case):
    """使用已有可信镜像真实隔离执行，不拉取镜像、不调用模型、不使用评测仓库。"""
    from repoharness.context.manager import ContextManager
    from repoharness.context.results import ResultStore
    from repoharness.contracts import ToolResult

    source = tmp_path / "source"
    source.mkdir()
    (source / "marker.txt").write_text("original")
    workspace = create_workspace(source, tmp_path / "runs")
    commands = {
        "middle": "print('START\\n' + 'x'*70000 + 'IMPORTANT_MIDDLE' + 'y'*70000 + '\\nEND')",
        "quota": "print('x' * (5 * 1024 * 1024))",
        "timeout": "import time; print('START', flush=True); time.sleep(60)",
        "oom": "a=bytearray(256*1024*1024); print(len(a))",
    }
    config = TaskConfig.model_validate(
        {
            "memory_mb": 128,
            "tests": {
                "probe": {
                    "argv": ["python", "-c", commands[case]],
                    "timeout_seconds": 1 if case == "timeout" else 30,
                }
            },
        }
    )
    runner = DockerTestRunner(workspace, config, capture_full_output=True)
    result = runner.execute("probe")
    expected = {"timeout": "test_timeout", "oom": "test_oom"}.get(case)
    assert result.error_type == expected, result.model_dump_json()
    assert result.ok == (expected is None)
    assert workspace.original_unchanged()
    assert result.isolation["NetworkMode"] == "none"
    assert result.isolation["ReadonlyRootfs"] is True
    assert Path(result.output_log).is_file()
    assert Path(result.output_log).stat().st_size == result.output_saved_bytes
    ctx = ContextManager(
        ResultStore(workspace.run_dir, ContextConfig()),
        api_format="openai",
        max_output_tokens=8192,
    )
    ctx.observe(
        ToolCall(id="test", name="run_tests"),
        ToolResult(
            ok=result.ok,
            error_type=result.error_type,
            output=result.model_dump(mode="json"),
        ),
    )
    result_id = ctx.store.calls["test"]
    if case == "middle":
        assert "IMPORTANT_MIDDLE" not in result.output
        page = ctx.store.read(result_id, "test_log", 70000, 100)
        assert "IMPORTANT_MIDDLE" in page["content"] and not page["source_truncated"]
    if case == "quota":
        assert result.output_saved_bytes == 4 * 1024 * 1024
        assert result.output_bytes > result.output_saved_bytes
        assert ctx.store.read(result_id, "test_log", 0, 100)["source_truncated"]
    remaining = runner.cli.run(["ps", "-aq", "--filter", "id=" + result.container_id])
    assert remaining.stdout.strip() == ""
