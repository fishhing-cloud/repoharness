"""验证 Review 数据适配、证据复核、人工/模型匹配与公共评测，无真实 API 调用。"""

import json
from copy import deepcopy

import pytest
from pydantic import ValidationError

from repoharness.contracts import ModelResponse, RunResult, TokenUsage, ToolCall
from repoharness.evaluation.benchmark import BenchmarkRunner
from repoharness.evaluation.config import BenchmarkConfig, ReviewEvaluationConfig
from repoharness.evaluation.reporting import save_summary
from repoharness.evaluation.review import ReviewEvaluator, load_references, review_metrics
from repoharness.evaluation.review_dataset import ReviewBenchAdapter
from repoharness.evaluation.review_matching import (
    ReviewJudgment,
    fingerprint,
    model_judgment,
    validate_judgment,
)
from repoharness.execution.config import TaskConfig
from repoharness.execution.docker_cli import DockerCLI
from repoharness.review.schemas import SubmitFindingsArgs
from repoharness.review.session import ReviewSession
from repoharness.review.snapshot import prepare_review
from repoharness.sessions.artifacts import write_json
from repoharness.sessions.recorder import SessionRecorder
from repoharness.settings import ModelSettings
from repoharness.tasks.runner import RunArtifact
from repoharness.workspaces.copy_workspace import create_workspace


@pytest.fixture
def data(tmp_path):
    """构造公开 base/head 和私有 TP/FP，重复与范围外问题均有可审计原始记录。"""
    root = tmp_path / "data"
    task = root / "tasks/review/sample"
    for side, value in (("base", "amount * 0.8"), ("head", "amount - 20")):
        (task / side).mkdir(parents=True)
        (task / side / "checkout.py").write_text(
            f"def total(amount):\n    return {value}\n", encoding="utf-8"
        )
        (task / side / "old.py").write_text("unchanged = 1\n", encoding="utf-8")
    write_json(
        task / "review.json",
        {
            "title": "Checkout refactor",
            "description": "Keep percentage discount",
            "base_path": "base",
            "base_label": "a" * 40,
            "head_label": "b" * 40,
            "source_kind": "synthetic",
        },
    )
    write_json(task / "task-config.example.json", {"editable_patterns": []})
    write_json(task / "environment.json", {"use_repository_dockerfile": False})
    finding = {
        "file": "checkout.py",
        "start_line": 2,
        "end_line": 2,
        "message": "PRIVATE_REFERENCE_CANARY: percentage replaced with fixed amount",
        "tp_fp": "tp",
        "severity": "high",
        "category": "correctness",
        "difficulty": "easy",
    }
    private = root / "evaluation/review/sample"
    private.mkdir(parents=True)
    write_json(
        private / "golden-comments.json",
        {
            "pr": {"base": "a" * 40, "head": "b" * 40},
            "findings": [
                finding,
                finding | {"tp_fp": "fp"},
                finding | {"message": "duplicate"},
                finding | {"file": "old.py", "start_line": 1, "end_line": 1},
            ],
        },
    )
    write_json(
        private / "reference-groups.json",
        [{"source_indices": [0, 2], "reason": "Same percentage arithmetic root cause"}],
    )
    return root


def artifact_for(root, tmp_path, *, findings=True):
    """产生真实 Review 工具语义和记录器工件，供评分路径使用，不伪造引用或版本。"""
    case = ReviewBenchAdapter(root).load("sample")
    workspace = create_workspace(case.repo, tmp_path / "work")
    review = ReviewSession(prepare_review(case.review_input, workspace))
    review.get_diff(None, 0, 20, 12000)
    review.get_diff("checkout.py", 0, 20, 12000)
    record = review.read_evidence("head", "checkout.py", 1, 2)
    item = {
        "path": "checkout.py",
        "side": "head",
        "start_line": 2,
        "end_line": 2,
        "severity": "high",
        "title": "Fixed amount is not percentage",
        "description": "Different totals for amount=200",
        "impact": "Wrong charged total",
        "suggestion": "Multiply amount by 0.8",
        "evidence_ids": [record.id],
    }
    review.submit(SubmitFindingsArgs(summary="Done", findings=[item] if findings else []))
    result = RunResult(
        status="completed",
        rounds=2,
        tool_counts=4,
        tool_success_count=3,
        usages=[TokenUsage(input_tokens=10, output_tokens=5)],
    )
    review.finish(result)
    recorder = SessionRecorder(
        workspace, "review", {"execution": TaskConfig().model_dump(mode="json")}
    )
    recorder.finish(result)
    return case, RunArtifact(workspace.run_dir, "review", result, TaskConfig()), review


def payload():
    """构造纯匹配输入，以不同措辞和重复条目检验一对一及统计逻辑。"""
    return {
        "candidates": [
            {"citation_valid": True, "severity": "high"},
            {"citation_valid": True, "severity": "high"},
            {"citation_valid": False, "severity": "low"},
        ],
        "references": [
            {"id": "g000", "aliases": [{"severity": "high"}]},
            {"id": "g001", "aliases": [{"severity": "medium"}]},
        ],
    }


def verdict(value):
    """为固定载荷建立一个匹配、一个重复和一个无效候选的完整判定。"""
    return ReviewJudgment.model_validate(
        {
            "input_sha256": fingerprint(value),
            "decisions": [
                {"candidate_id": 0, "reference_id": "g000", "reason": "same arithmetic cause"},
                {"candidate_id": 1, "duplicate_of": 0, "reason": "same concern"},
                {"candidate_id": 2, "reason": "unverifiable citation"},
            ],
        }
    )


def test_load_never_reads_private_labels_and_protects_base(data):
    """损坏私有标签不影响公开加载；base_path 越界在创建任务前拒绝。"""
    private = data / "evaluation/review/sample/golden-comments.json"
    private.write_text("PRIVATE_NOT_JSON", encoding="utf-8")
    case = ReviewBenchAdapter(data).load("sample")
    assert case.mode == "review" and case.prepare_environment is False
    assert "PRIVATE_NOT_JSON" not in repr(case)
    path = case.review_input
    spec = json.loads(path.read_text())
    write_json(path, spec | {"base_path": "../../elsewhere"})
    with pytest.raises(ValueError, match="base_path"):
        ReviewBenchAdapter(data).load("sample")


def test_calibration_uses_real_snapshots_and_explicit_groups(data, tmp_path):
    """保留 FP 并排除范围外 TP，重复只消耗一个根因，不调用模型或 Docker。"""
    adapter = ReviewBenchAdapter(data)
    case = adapter.load("sample")
    result = adapter.calibrate(case, case.execution, tmp_path / "cal", DockerCLI())
    assert result["calibrated"] and result["reference_count"] == 1
    assert (result["source_tp"], result["source_fp"], result["excluded_count"]) == (3, 1, 1)
    assert result["resolved"] is None


def test_calibration_runner_lazy_does_not_prepare_docker(data, tmp_path, monkeypatch):
    """复用原 BenchmarkRunner，静态审查不要求无关的镜像构建成功。"""

    def forbidden(*args, **kwargs):
        raise AssertionError("static calibration must not prepare Docker")

    monkeypatch.setattr("repoharness.environments.session.TaskEnvironment.prepare", forbidden)
    config = BenchmarkConfig(
        mode="review",
        dataset_dir=data,
        task_ids=["sample"],
        output_dir=tmp_path / "benchmark",
    )
    runner = BenchmarkRunner(config)
    summary = runner.run()
    assert summary["report_ready"] and summary["resolved_rate"] is None
    assert (runner.directory / "summary.md").is_file()


@pytest.mark.parametrize("fault", ["duplicate_group", "wrong_commit", "invalid_line"])
def test_bad_labels_cannot_pass_calibration(data, tmp_path, fault):
    """数据错误必须作为评分故障暴露，不能静默跳过、减少分母。"""
    private = data / "evaluation/review/sample"
    if fault == "duplicate_group":
        write_json(private / "reference-groups.json", [{"source_indices": [0, 0], "reason": "bad"}])
    else:
        path = private / "golden-comments.json"
        labels = json.loads(path.read_text())
        if fault == "wrong_commit":
            labels["pr"]["head"] = "c" * 40
        else:
            labels["findings"][0]["end_line"] = 999
        write_json(path, labels)
    adapter = ReviewBenchAdapter(data)
    with pytest.raises(ValueError):
        adapter.calibrate(adapter.load("sample"), TaskConfig(), tmp_path / "cal", DockerCLI())


def test_one_to_one_metrics_include_duplicates_and_invalid_citations():
    """重复不重复获分，也不从精度分母消失；无效引用独立计数。"""
    value = payload()
    judgment = validate_judgment(verdict(value), value)
    metrics = review_metrics(value, judgment)
    assert (metrics["tp"], metrics["fp"], metrics["fn"]) == (1, 2, 1)
    assert metrics["precision"] == pytest.approx(1 / 3)
    assert metrics["recall"] == 0.5 and metrics["f1"] == 0.4
    assert metrics["duplicate_count"] == metrics["invalid_citation_count"] == 1


@pytest.mark.parametrize(
    "fault", ["missing", "repeat_gold", "wrong_hash", "invalid_reference", "bad_citation"]
)
def test_invalid_judgments_rejected(fault):
    """逐条覆盖、固定输入、根因 ID 与证据约束均由代码核验，不信任模型自由输出。"""
    value = payload()
    raw = verdict(value).model_dump()
    if fault == "missing":
        raw["decisions"].pop()
    elif fault == "repeat_gold":
        raw["decisions"][1].update(duplicate_of=None, reference_id="g000")
    elif fault == "wrong_hash":
        raw["input_sha256"] = "f" * 64
    elif fault == "invalid_reference":
        raw["decisions"][0]["reference_id"] = "unknown"
    else:
        raw["decisions"][2]["reference_id"] = "g001"
    with pytest.raises(ValueError):
        validate_judgment(ReviewJudgment.model_validate(raw), value)


def test_duplicate_cycles_and_conflicting_verdicts_rejected():
    """重复关系只能指向更早候选；同一候选不能同时匹配并声明重复。"""
    raw = verdict(payload()).model_dump()
    raw["decisions"][1]["duplicate_of"] = 1
    with pytest.raises(ValidationError):
        ReviewJudgment.model_validate(raw)


def test_manual_pending_then_score_and_artifact_unchanged(data, tmp_path):
    """缺人工决定时只保存待审 JSON，复核后可 score；工作报告和源仓库不被更改。"""
    case, artifact, _ = artifact_for(data, tmp_path)
    original = (artifact.run_dir / "findings.json").read_bytes()
    decisions = tmp_path / "decisions"
    decisions.mkdir()
    adapter = ReviewBenchAdapter(data, ReviewEvaluationConfig(decisions_dir=decisions))
    pending = adapter.evaluate(case, artifact, tmp_path / "pending", DockerCLI())
    assert pending["status"] == "awaiting_adjudication"
    request = json.loads((tmp_path / "pending/judgment-request.json").read_text())
    write_json(
        decisions / (artifact.run_dir.name + ".json"),
        {
            "input_sha256": request["input_sha256"],
            "decisions": [
                {"candidate_id": 0, "reference_id": "g000", "reason": "Same percentage bug"}
            ],
        },
    )
    config = BenchmarkConfig(
        mode="review",
        dataset_dir=data,
        task_ids=["sample"],
        output_dir=tmp_path / "scored",
        operation="score",
        predictions={"sample": [artifact.run_dir]},
        review=adapter.config,
    )
    summary = BenchmarkRunner(config).run()
    assert summary["report_ready"] and summary["review_metrics"]["tp"] == 1
    assert summary["tool_success_rate"] == 0.75
    assert (artifact.run_dir / "findings.json").read_bytes() == original
    assert "PRIVATE_REFERENCE_CANARY" not in (artifact.run_dir / "run.json").read_text()


def test_tampered_evidence_does_not_score(data, tmp_path):
    """报告自带 quote 或文件哈希被改后，必须重新核对真实 head 而不能照单全收。"""
    case, artifact, review = artifact_for(data, tmp_path)
    path = artifact.run_dir / "findings.json"
    raw = json.loads(path.read_text())
    raw["evidence"][0]["quote"] = "forged text"
    write_json(path, raw)
    labels = load_references(data / "evaluation/review/sample", review.snapshot)
    evaluator = ReviewEvaluator(ReviewEvaluationConfig())
    result = evaluator.evaluate(artifact, review.snapshot, labels, tmp_path / "pending")
    request = json.loads((tmp_path / "pending/judgment-request.json").read_text())
    assert result["status"] == "awaiting_adjudication"
    assert request["candidates"][0]["citation_valid"] is False


def test_wrong_artifact_version_is_error(data, tmp_path):
    """另一版本工件不能串到当前任务，错误不会变成模型漏检。"""
    case, artifact, _ = artifact_for(data, tmp_path)
    path = artifact.run_dir / "findings.json"
    raw = json.loads(path.read_text())
    raw["task"]["base"]["version"] = "wrong"
    write_json(path, raw)
    with pytest.raises(ValueError, match="base/head"):
        ReviewBenchAdapter(data).evaluate(case, artifact, tmp_path / "score", DockerCLI())


def test_empty_submission_is_scored_without_model(data, tmp_path):
    """没有候选不需要语义模型，TP=0/FN>0，不能误算为成功审查。"""
    case, artifact, _ = artifact_for(data, tmp_path, findings=False)
    adapter = ReviewBenchAdapter(data, ReviewEvaluationConfig(matching="llm"))
    result = adapter.evaluate(case, artifact, tmp_path / "empty", DockerCLI())
    assert result["status"] == "reviewed"
    assert result["review_metrics"]["fn"] == 1 and result["review_metrics"]["precision"] is None
    assert result["judge"]["calls"] == 0


@pytest.mark.parametrize("error", ["runtime_environment_failed", "docker_error", "tests_failed"])
def test_lazy_environment_fault_not_hidden_by_valid_review(data, tmp_path, error):
    """合法空报告不能遮盖实际执行环境故障；普通断言失败仍可正常统计审查结果。"""
    case, artifact, _ = artifact_for(data, tmp_path, findings=False)
    path = artifact.run_dir / "findings.json"
    raw = json.loads(path.read_text())
    raw["test_runs"] = [{"ok": False, "error_type": error}]
    write_json(path, raw)
    result = ReviewBenchAdapter(data).evaluate(case, artifact, tmp_path / "graded", DockerCLI())
    assert result["status"] == ("reviewed" if error == "tests_failed" else "environment_error")


def test_model_matching_finite_retry_and_usage(tmp_path, monkeypatch):
    """评分模型修正一次非法 JSON；全部调用 usage 另记，不污染 Agent 工具指标。"""
    value = payload()
    responses = iter(
        [
            ModelResponse(content="bad-json", usage=TokenUsage(input_tokens=10, output_tokens=2)),
            ModelResponse(
                content=verdict(value).model_dump_json(),
                usage=TokenUsage(input_tokens=20, output_tokens=5),
            ),
        ]
    )
    calls = []

    def complete(self, messages, tools):
        calls.append(deepcopy(messages))
        assert tools == []
        return next(responses)

    monkeypatch.setattr("repoharness.models.model_client.ModelClient.complete", complete)
    connection = ModelSettings("fake", "openai", "judge-test", "https://example.invalid")
    judgment, info = model_judgment(value, connection, tmp_path / "judge", 2)
    assert len(judgment.decisions) == 3 and len(calls) == info["calls"] == 2
    assert info["usage"] == {"input_tokens": 30, "output_tokens": 7}
    assert (tmp_path / "judge/judge-responses.json").is_file()


def test_review_summary_micro_metrics_and_fault_gate(tmp_path):
    """任务资源统计共用旧口径；审查得分按计数加权，待复核和故障不生成 Markdown。"""
    metrics = review_metrics(payload(), verdict(payload()))
    row = {
        "task_id": "a",
        "repeat": 1,
        "task_mode": "review",
        "status": "reviewed",
        "resolved": None,
        "review_metrics": metrics,
        "judge": {"method": "manual"},
        "tool_calls": 3,
        "tool_success_count": 2,
        "model_rounds": 2,
        "usage": {"input_tokens": 100, "output_tokens": 10},
    }
    summary = save_summary(tmp_path, "score", [row], 1)
    text = (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert summary["resolved_rate"] is None and summary["FAIL_TO_PASS"] is None
    assert summary["review_metrics"]["precision"] == pytest.approx(1 / 3)
    assert "tool_success_rate" in text and "llm_proxy" in text and "recall" in text
    for status in ("awaiting_adjudication", "evaluation_error", "environment_error"):
        save_summary(tmp_path, "score", [row | {"status": status}], 1)
        assert not (tmp_path / "summary.md").exists()
        assert (tmp_path / "summary.json").is_file()


@pytest.mark.parametrize("environment_policy", ["lazy", "prepare"])
def test_review_run_uses_shared_loop_and_separate_adjudication(
    data, tmp_path, monkeypatch, environment_policy
):
    """端到端 run 经由公共 Loop/Tools/Recorder；标签和人工评分不进入模型会话。"""
    models = []
    prepared = []

    class ReviewModel:
        """仅给出固定演示动作，证据 ID 从真实工具观察提取，不读取私有答案。"""

        def __init__(self, **kwargs):
            self.requests = []
            models.append(self)

        def complete(self, messages, tools):
            self.requests.append(deepcopy(messages))
            step = len(self.requests)
            if step == 1:
                name, args = "get_review_diff", {}
            elif step == 2:
                name, args = "get_review_diff", {"path": "checkout.py"}
            elif step == 3:
                name, args = "read_review_file", {"path": "checkout.py"}
            elif step == 4:
                evidence_id = next(
                    m.content for m in reversed(messages) if m.role == "tool"
                ).output["id"]
                name, args = (
                    "submit_findings",
                    {
                        "summary": "Observed percentage regression",
                        "findings": [
                            {
                                "path": "checkout.py",
                                "side": "head",
                                "start_line": 2,
                                "end_line": 2,
                                "severity": "high",
                                "title": "Fixed subtraction changes percentage",
                                "description": "amount=200 charges a different price",
                                "impact": "Wrong price",
                                "suggestion": "Restore percentage calculation",
                                "evidence_ids": [evidence_id],
                            }
                        ],
                    },
                )
            else:
                return ModelResponse(content="Completed review")
            return ModelResponse(
                tool_calls=[ToolCall(id=f"c{step}", name=name, arguments=json.dumps(args))]
            )

    def prepare(self):
        """替代外部 Docker 操作，但保留真实公共装配和工具执行。"""
        prepared.append(self.workspace.path)
        return self.config

    monkeypatch.setattr("repoharness.tasks.runner.ModelClient", ReviewModel)
    monkeypatch.setattr("repoharness.environments.session.TaskEnvironment.prepare", prepare)
    config = BenchmarkConfig(
        mode="review",
        dataset_dir=data,
        task_ids=["sample"],
        operation="run",
        output_dir=tmp_path / "end-to-end",
        review=ReviewEvaluationConfig(environment=environment_policy),
    )
    connection = ModelSettings("fake", "openai", "offline-review", "https://example.invalid")
    runner = BenchmarkRunner(config, model=connection)
    summary = runner.run()
    row = summary["rows"][0]
    assert row["runtime_status"] == "completed" and row["tool_success_rate"] == 1
    assert row["status"] == "awaiting_adjudication" and not summary["report_ready"]
    assert len(prepared) == (1 if environment_policy == "prepare" else 0)
    assert "PRIVATE_REFERENCE_CANARY" not in repr(models[0].requests)
    assert not (runner.directory / "summary.md").is_file()


@pytest.mark.parametrize("mode", ["fix", "review"])
def test_campaign_config_snapshot_matches_task_mode(tmp_path, mode):
    """两类评测的配置快照名称对应模式，校准不依赖模型、Docker 或真实数据。"""
    from repoharness.evaluation.datasets import dataset_adapter
    from repoharness.evaluation.fix_dataset import SWEBenchLiteAdapter

    class Adapter:
        def load(self, task_id):
            raise ValueError("工程测试：只检查保存配置的公共边界")

    spec = BenchmarkConfig(
        mode=mode,
        dataset_dir=tmp_path / "data",
        task_ids=["sample"],
        output_dir=tmp_path / "results",
        operation="calibrate",
    )
    runner = BenchmarkRunner(spec, adapter=Adapter())
    runner.run()
    snapshot = json.loads((runner.directory / f"benchmark-{mode}.json").read_text())
    assert snapshot["mode"] == mode
    assert "dataset" not in snapshot
    other_mode = "fix" if mode == "review" else "review"
    assert not (runner.directory / f"benchmark-{other_mode}.json").exists()
    expected = ReviewBenchAdapter if mode == "review" else SWEBenchLiteAdapter
    assert isinstance(dataset_adapter(mode, tmp_path), expected)
