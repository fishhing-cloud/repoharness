"""验证工具计数、完整汇总、故障不生成 Markdown、旧工件恢复与缺失指标语义。"""

import json

import pytest
from pydantic import ValidationError

from repoharness.contracts import ModelResponse, RunResult, RuntimeConfig, TokenUsage, ToolCall
from repoharness.evaluation.benchmark import load_artifact
from repoharness.evaluation.reporting import save_summary
from repoharness.execution.config import TaskConfig
from repoharness.fix.schemas import FixInput
from repoharness.fix.session import FixSession
from repoharness.review.session import ReviewSession
from repoharness.review.snapshot import prepare_review
from repoharness.sessions.recorder import SessionRecorder
from repoharness.workspaces.copy_workspace import create_workspace
from tests.test_runtime import EchoTool, echo_call, make_runtime, tool_response


def row(task="one", **updates):
    """生成有完整指标的已评分任务；正常未修好也属于评分流程成功。"""
    value = {
        "task_id": task,
        "repeat": 1,
        "status": "resolved",
        "resolved": True,
        "runtime_status": "completed",
        "model_rounds": 3,
        "tool_calls": 2,
        "tool_success_count": 1,
        "tool_success_rate": 0.5,
        "usage": {"input_tokens": 100, "output_tokens": 20},
        "FAIL_TO_PASS": {"passed": 1, "total": 1},
        "PASS_TO_PASS": {"passed": 3, "total": 3},
    }
    return value | updates


def test_runtime_counts_failure_and_recovery_from_real_tool_results():
    """非法参数、未知工具失败与后续成功都进入分母，不通过模型文字声明计算。"""
    runtime, _ = make_runtime(
        [
            tool_response(ToolCall(id="bad", name="echo", arguments="{broken")),
            tool_response(ToolCall(id="missing", name="missing")),
            tool_response(echo_call("good")),
            ModelResponse(content="done"),
        ],
        [EchoTool()],
    )
    result = runtime.run("test")
    assert result.tool_counts == 3 and result.tool_success_count == 1
    assert result.tool_success_rate == pytest.approx(1 / 3)
    assert result.model_dump()["tool_success_rate"] == pytest.approx(1 / 3)


def test_budget_rejection_counts_as_failed_call_without_executing_it():
    """请求中的每个配对结果都统计，但执行预算仍限制实际分发次数。"""
    tool = EchoTool()
    runtime, _ = make_runtime(
        [tool_response(echo_call("one"), echo_call("two"), echo_call("three"))],
        [tool],
        RuntimeConfig(max_tool_calls=1),
    )
    result = runtime.run("test")
    assert tool.values == ["hello"] and result.status == "tool_limit"
    assert result.tool_counts == 3 and result.tool_success_count == 1
    assert result.tool_success_rate == pytest.approx(1 / 3)


def test_zero_calls_and_legacy_missing_success_count_are_not_zero_rate():
    """没有调用或旧记录缺少成功数时比例未知，不能伪装成 0% 或 100%。"""
    runtime, _ = make_runtime([ModelResponse(content="done"), ModelResponse(content="again")])
    first = runtime.run("first")
    second = runtime.run("second")
    assert first.tool_success_count == second.tool_success_count == 0
    assert first.tool_success_rate is None and second.tool_counts == 0
    assert RunResult(status="completed", tool_counts=2).tool_success_rate is None
    with pytest.raises(ValidationError, match="成功次数"):
        RunResult(status="completed", tool_counts=1, tool_success_count=2)


def test_summary_contains_requested_metrics_and_uses_weighted_tool_rate(tmp_path):
    """成功率以次数汇总，不能平均两次运行的工具成功率或丢掉未修复任务。"""
    rows = [
        row(),
        row(
            "two",
            status="unresolved",
            resolved=False,
            model_rounds=4,
            tool_calls=8,
            tool_success_count=8,
            tool_success_rate=1.0,
            FAIL_TO_PASS={"passed": 0, "total": 1},
        ),
    ]
    summary = save_summary(tmp_path, "run", rows, 2)
    assert summary["report_ready"] and summary["resolved_rate"] == 0.5
    assert summary["model_rounds"] == 7 and summary["tool_calls"] == 10
    assert summary["tool_success_count"] == 9 and summary["tool_success_rate"] == 0.9
    assert summary["FAIL_TO_PASS"] == {"passed": 1, "total": 2}
    assert summary["PASS_TO_PASS"] == {"passed": 6, "total": 6}
    text = (tmp_path / "summary.md").read_text(encoding="utf-8")
    for name in (
        "FAIL_TO_PASS.passed / total",
        "PASS_TO_PASS.passed / total",
        "resolved_rate",
        "model_rounds",
        "tool_calls",
        "usage.input_tokens",
        "usage.output_tokens",
        "tool_success_rate",
        "90.00%",
        "50.00%",
        "1 / 2",
        "6 / 6",
    ):
        assert name in text


@pytest.mark.parametrize(
    "status", ["environment_error", "evaluation_error", "interrupted", "running"]
)
def test_faults_and_interruption_do_not_leave_markdown_but_keep_json(tmp_path, status):
    """已有摘要也必须在发现故障后清除，逐项诊断和失败分母继续保留。"""
    save_summary(tmp_path, "run", [row()], 1)
    assert (tmp_path / "summary.md").exists()
    summary = save_summary(tmp_path, "run", [row(), row("bad", status=status, resolved=None)], 2)
    assert not summary["report_ready"] and not (tmp_path / "summary.md").exists()
    assert json.loads((tmp_path / "summary.json").read_text())["attempted_runs"] == 2


def test_partial_campaign_waits_for_all_jobs_before_markdown(tmp_path):
    """第一项成功不能提前生成看似完整的摘要，全部任务结束后才生成。"""
    assert not save_summary(tmp_path, "run", [row()], 2)["report_ready"]
    assert not (tmp_path / "summary.md").exists()
    assert save_summary(tmp_path, "run", [row(), row("two")], 2)["report_ready"]


def test_unknown_usage_and_tool_success_are_visible_without_zero_filling(tmp_path):
    """缺失指标可以展示，但必须保留未知状态与 coverage，不能暗中补零。"""
    summary = save_summary(
        tmp_path,
        "score",
        [
            row(
                tool_success_count=None,
                tool_success_rate=None,
                usage={"input_tokens": None, "output_tokens": 20},
            )
        ],
        1,
    )
    assert summary["report_ready"] and summary["tool_success_rate"] is None
    assert summary["usage"]["input_tokens"]["unknown_runs"] == 1
    assert "未知" in (tmp_path / "summary.md").read_text(encoding="utf-8")


def test_calibration_displays_reference_counts_without_agent_success_rate(tmp_path):
    """校准成绩与 Agent 成绩分开，模型和工具未调用时不能声称成功率为零。"""
    item = row(
        status="calibrated",
        resolved=None,
        calibrated=True,
        model_rounds=0,
        tool_calls=0,
        tool_success_count=0,
        tool_success_rate=None,
        usage={"input_tokens": 0, "output_tokens": 0},
        unfixed={
            "FAIL_TO_PASS": {"passed": 0, "total": 1},
            "PASS_TO_PASS": {"passed": 76, "total": 76},
        },
        reference={
            "FAIL_TO_PASS": {"passed": 1, "total": 1},
            "PASS_TO_PASS": {"passed": 76, "total": 76},
        },
    )
    summary = save_summary(tmp_path, "calibrate", [item], 1)
    assert summary["report_ready"] and summary["resolved_rate"] is None
    text = (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert "76 / 76" in text and "参考修复" in text and "校准不计 Agent 成功率" in text
    assert not save_summary(tmp_path, "calibrate", [item | {"status": "calibration_failed"}], 1)[
        "report_ready"
    ]
    assert not (tmp_path / "summary.md").exists()


def workspace(tmp_path):
    """创建独立小仓库，测试持久化时不访问真实 API 或 Docker。"""
    source = tmp_path / "repo"
    source.mkdir()
    (source / "code.py").write_bytes(b"value = 0\n")
    return create_workspace(source, tmp_path / "runs")


def test_metric_reaches_run_turn_event_fix_and_generic_reports(tmp_path):
    """运行记录、逐轮快照、事件、通用报告与 Fix 报告采用相同成功率。"""
    task = workspace(tmp_path)
    recorder = SessionRecorder(task, "fix", {"execution": TaskConfig().model_dump(mode="json")})
    runtime, _ = make_runtime(
        [tool_response(echo_call()), ModelResponse(content="done")], [EchoTool()]
    )
    runtime.on_checkpoint = recorder.checkpoint
    runtime.on_tool_result = recorder.observe_tool
    runtime.on_run_finished = recorder.finish
    result = runtime.run("test")
    for name in ("run.json", "turns/0001.json", "session.json"):
        data = json.loads((task.run_dir / name).read_text())
        assert data["tool_success_count"] == 1 and data["tool_success_rate"] == 1.0
    events = [json.loads(line) for line in (task.run_dir / "events.jsonl").read_text().splitlines()]
    assert events[-1]["tool_success_rate"] == 1.0
    assert "100.00%" in (task.run_dir / "result.md").read_text(encoding="utf-8")
    fix = FixSession(
        task, TaskConfig(), None, issue=FixInput(task_id="test", title="bug", description="repair")
    )
    fix.finish(result)
    data = json.loads((task.run_dir / "fix-result.json").read_text())
    assert data["runtime"]["tool_success_count"] == 1
    assert "100.00%" in (task.run_dir / "report.md").read_text(encoding="utf-8")


def test_review_report_reuses_same_metrics(tmp_path):
    """Review 的结构化 finding 文件及最终报告同样展示工具成功率。"""
    task = workspace(tmp_path)
    base = tmp_path / "base"
    base.mkdir()
    (base / "code.py").write_bytes(b"value = 1\n")
    spec = tmp_path / "review.json"
    spec.write_text(json.dumps({"title": "check", "description": "review", "base_path": str(base)}))
    review = ReviewSession(prepare_review(spec, task))
    review.finish(RunResult(status="completed", tool_counts=2, tool_success_count=1))
    data = json.loads((task.run_dir / "findings.json").read_text())
    assert data["runtime"]["tool_success_rate"] == 0.5
    assert '"tool_success_rate": 0.5' in (task.run_dir / "report.md").read_text(encoding="utf-8")


def test_legacy_artifact_recovers_only_when_recorded_outcomes_match_count(tmp_path):
    """旧单轮工件可恢复真实成功数，数量不符的旧多轮历史必须保留未知。"""
    (tmp_path / "run-config.json").write_text(
        json.dumps({"execution": TaskConfig().model_dump(mode="json")})
    )
    data = {
        "task_mode": "fix",
        "status": "completed",
        "tool_counts": 2,
        "messages": [
            {"role": "tool", "content": {"ok": True}},
            {"role": "tool", "content": {"ok": False}},
        ],
    }
    (tmp_path / "run.json").write_text(json.dumps(data))
    assert load_artifact(tmp_path).result.tool_success_rate == 0.5
    data["tool_counts"] = 1
    (tmp_path / "run.json").write_text(json.dumps(data))
    assert load_artifact(tmp_path).result.tool_success_count is None


@pytest.mark.parametrize(
    "usages, expected_input, expected_output, missing_input, missing_output",
    [
        ([TokenUsage(), TokenUsage(input_tokens=100, output_tokens=20)], 100, 20, 1, 1),
        ([TokenUsage(input_tokens=100), TokenUsage(input_tokens=200, output_tokens=30)],
         300, 30, 0, 1),
        ([TokenUsage(), TokenUsage()], None, None, 2, 2),
        ([TokenUsage(input_tokens=0, output_tokens=0)], 0, 0, 0, 0),
    ],
)
def test_usage_retains_successful_responses_with_partial_missing_fields(
    usages, expected_input, expected_output, missing_input, missing_output
):
    """超时前后成功响应均累计；输入输出分别识别缺失，真实零与未知保持区分。"""
    result = RunResult(status="completed", usages=usages)
    metrics = result.usage_metrics()
    assert metrics["input_tokens"] == expected_input
    assert metrics["output_tokens"] == expected_output
    assert metrics["missing_input_tokens"] == missing_input
    assert metrics["missing_output_tokens"] == missing_output


def test_summary_includes_successful_retry_usage_and_marks_missing_attempts(tmp_path):
    """部分缺失运行继续贡献成功调用用量，两个报告渲染器使用同一缺失标记。"""
    from repoharness.evaluation.reporting import _run_usage_text

    partial = RunResult(status="completed", usages=[
        TokenUsage(input_tokens=200, output_tokens=40), TokenUsage(),
        TokenUsage(input_tokens=300, output_tokens=60),
    ]).usage_metrics()
    summary = save_summary(tmp_path, "run", [row(), row("retry", usage=partial)], 2)
    assert summary["usage"]["input_tokens"] == {
        "known_total": 600, "reported_runs": 2, "partial_runs": 1,
        "unknown_runs": 0, "unknown_attempts": 1,
    }
    assert summary["usage"]["output_tokens"]["known_total"] == 120
    text = (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert "600（已知部分；1 次调用用量缺失）" in text
    assert "500（已知部分；1 次调用缺失）" in text
    assert _run_usage_text(partial, "output_tokens") == "100（已知部分；1 次调用缺失）"
