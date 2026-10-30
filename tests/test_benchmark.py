"""验证独立评测入口、标签隔离、工件评分、校准和失败分母；不调用网络。"""

import json
from pathlib import Path

import pytest

from repoharness.contracts import ModelResponse
from repoharness.environments.manager import EnvironmentManager, PreparedEnvironment
from repoharness.environments.schemas import EnvironmentError
from repoharness.evaluation.benchmark import BenchmarkRunner, load_artifact
from repoharness.evaluation.config import BenchmarkConfig, load_benchmark_config
from repoharness.evaluation.fix_dataset import SWEBenchLiteAdapter
from repoharness.settings import ModelSettings
from tests.fakes import ScriptedModel


def dataset(tmp_path, ids=("sample",)):
    """生成同布局的人工小数据包，私有标签特意写成不能作为输入解析的文本。"""
    root = tmp_path / "data"
    for task_id in ids:
        task = root / "tasks/fix" / task_id
        (task / "repo").mkdir(parents=True)
        (task / "repo/code.py").write_bytes(b"value = 0\n")
        (task / "issue.json").write_text(
            json.dumps({"task_id": task_id, "title": "bug", "description": "value wrong"})
        )
        private = root / "evaluation/fix" / task_id
        private.mkdir(parents=True)
        (private / "original-instance.json").write_text("PRIVATE_CANARY_NOT_PUBLIC_JSON")
    return root


def config(root, **updates):
    """固定重复次数和预算；输出在数据与源仓库之外。"""
    values = {
        "dataset_dir": root,
        "output_dir": root.parent / "benchmark",
        "task_ids": ["sample"],
        "operation": "run",
        "max_completion_corrections": 0,
    }
    return BenchmarkConfig.model_validate(values | updates)


@pytest.fixture
def prepared(monkeypatch):
    """只替代镜像准备，公共工作工厂、Loop 和落盘仍使用真实代码。"""
    calls = []

    def prepare(manager, workspace, configuration, hint):
        calls.append(workspace.source.parent.name)
        return PreparedEnvironment(
            configuration.model_copy(update={"image": "prepared:offline"}),
            workspace.run_dir / "environment.json",
            False,
        )

    monkeypatch.setattr(EnvironmentManager, "prepare", prepare)
    return calls


class Adapter:
    """加载使用真实白名单适配器，评分替代为明确的离线结果，检查调用顺序。"""

    def __init__(self, root):
        self.public = SWEBenchLiteAdapter(root)
        self.evaluated = []

    def load(self, task_id):
        return self.public.load(task_id)

    def evaluate(self, case, artifact, output, cli):
        assert (artifact.run_dir / "run.json").is_file()
        assert artifact.execution.image == "prepared:offline"
        self.evaluated.append(case.task_id)
        output.mkdir(parents=True)
        result = {"status": "resolved", "resolved": True, "private_reason": "PRIVATE_CANARY"}
        (output / "evaluation.json").write_text(json.dumps(result))
        return result

    def calibrate(self, case, configuration, output, cli):
        assert configuration.image == "prepared:offline"
        return {"status": "calibrated", "calibrated": True, "resolved": None}


@pytest.fixture
def offline_models(monkeypatch):
    """在测试内替换 ModelClient，每个任务仍取得独立的离线模型状态。"""
    models = []

    def create(**kwargs):
        model = ScriptedModel([ModelResponse(content="离线预设回答")])
        models.append(model)
        return model

    monkeypatch.setattr("repoharness.tasks.runner.ModelClient", create)
    return models


def connection():
    return ModelSettings("SECRET_CANARY", "openai", "offline-model", "https://example.invalid")


def test_adapter_load_does_not_read_private_labels(tmp_path):
    """私有 JSON 故意无效，公开任务仍能加载，说明没有把答案作为工作输入。"""
    root = dataset(tmp_path)
    case = SWEBenchLiteAdapter(root).load("sample")
    assert case.mode == "fix" and case.fix_input.name == "issue.json"
    assert "PRIVATE_CANARY" not in repr(case)


def test_benchmark_uses_shared_work_runner_and_keeps_scores_separate(
    tmp_path, prepared, offline_models
):
    """真实公共任务执行后才评分，评分标签不写回工作报告，也不进入模型请求。"""
    root = dataset(tmp_path)
    models = offline_models
    runner = BenchmarkRunner(config(root), model=connection(), adapter=Adapter(root))
    result = runner.run()
    assert result["resolved_runs"] == 1 and result["attempted_runs"] == 1
    row = result["rows"][0]
    directory = Path(row["agent_run_dir"])
    run_config = json.loads((directory / "run-config.json").read_text(encoding="utf-8"))
    assert run_config["origin"] == "benchmark" and run_config["task_mode"] == "fix"
    assert "SECRET_CANARY" not in (runner.directory / "benchmark-fix.json").read_text()
    assert "PRIVATE_CANARY" not in repr(models[0].requests)
    assert "private_reason" not in (directory / "fix-result.json").read_text()
    assert not (directory / "evaluation").exists()
    assert "environment_seconds" in row and "agent_seconds" in row


def test_score_existing_artifact_does_not_create_model(
    tmp_path, prepared, monkeypatch, offline_models
):
    """已有结果可以单独复评分，不再发模型请求或重新执行 Agent。"""
    root = dataset(tmp_path)
    first = BenchmarkRunner(config(root), model=connection(), adapter=Adapter(root)).run()
    path = Path(first["rows"][0]["agent_run_dir"])
    before = (path / "fix-result.json").read_bytes()

    def forbidden(**kwargs):
        raise AssertionError("score must never create a model")

    spec = config(root, operation="score", predictions={"sample": [path]})
    monkeypatch.setattr("repoharness.tasks.runner.ModelClient", forbidden)
    second = BenchmarkRunner(spec, adapter=Adapter(root)).run()
    assert second["resolved_runs"] == 1 and (path / "fix-result.json").read_bytes() == before
    assert load_artifact(path).result.messages == []


def test_calibration_needs_no_model_and_cannot_count_reference_as_agent_success(
    tmp_path, prepared, monkeypatch
):
    """参考补丁校准有独立分母，不能写成模型的任务成功率。"""
    root = dataset(tmp_path)

    def forbidden(**kwargs):
        raise AssertionError("calibrate must never create a model")

    monkeypatch.setattr("repoharness.tasks.runner.ModelClient", forbidden)
    summary = BenchmarkRunner(config(root, operation="calibrate"), adapter=Adapter(root)).run()
    assert summary["calibrated_runs"] == 1
    assert summary["resolved_runs"] is None and summary["resolved_rate"] is None
    assert summary["usage"]["input_tokens"]["known_total"] == 0


def test_environment_failures_stay_in_denominator_and_other_cases_continue(
    tmp_path, monkeypatch, prepared, offline_models
):
    """某个环境失败不能悄悄删除任务，后续任务仍可执行。"""
    root = dataset(tmp_path, ("bad", "good"))
    prepare = EnvironmentManager.prepare

    def fail_one(manager, workspace, configuration, hint):
        if workspace.source.parent.name == "bad":
            raise EnvironmentError("environment_build_failed", "offline failure")
        return prepare(manager, workspace, configuration, hint)

    monkeypatch.setattr(EnvironmentManager, "prepare", fail_one)
    summary = BenchmarkRunner(
        config(root, task_ids=["bad", "good"]),
        model=connection(),
        adapter=Adapter(root),
    ).run()
    assert summary["attempted_runs"] == summary["planned_runs"] == 2
    assert summary["environment_errors"] == 1 and summary["resolved_runs"] == 1


def test_cancel_preserves_partial_results_and_stops_queue(tmp_path, prepared, monkeypatch):
    """取消当次 Agent 后，不再启动后续数据任务，保留已完成的工作记录。"""
    root = dataset(tmp_path, ("one", "two"))

    class InterruptedModel(ScriptedModel):
        def complete(self, messages, tools):
            raise KeyboardInterrupt

    monkeypatch.setattr("repoharness.tasks.runner.ModelClient", lambda **kw: InterruptedModel([]))
    runner = BenchmarkRunner(
        config(root, task_ids=["one", "two"]),
        model=connection(),
        adapter=Adapter(root),
    )
    summary = runner.run()
    assert not summary["complete"] and summary["attempted_runs"] == 1
    assert summary["rows"][0]["status"] == "interrupted"
    assert (runner.directory / "summary.json").is_file()


def test_wrong_task_artifact_rejected_before_hidden_tests(tmp_path, prepared, offline_models):
    """同一代码快照的不同 Issue 也必须区分，不能把别的任务补丁记到当前任务。"""
    root = dataset(tmp_path, ("sample", "other"))
    summary = BenchmarkRunner(config(root), model=connection(), adapter=Adapter(root)).run()
    artifact = load_artifact(Path(summary["rows"][0]["agent_run_dir"]))
    adapter = SWEBenchLiteAdapter(root)
    with pytest.raises(ValueError, match="Issue"):
        adapter.evaluate(adapter.load("other"), artifact, tmp_path / "evaluation", None)


@pytest.mark.parametrize("task_ids", [["../outside"], ["same", "same"]])
def test_benchmark_config_rejects_unsafe_or_duplicate_ids(tmp_path, task_ids):
    """分组和重复次数显式配置，任务 ID 不应偷偷变成目录穿越。"""
    with pytest.raises(ValueError):
        config(tmp_path, task_ids=task_ids)


def test_benchmark_paths_relative_to_its_config(tmp_path):
    """评测配置独立解析路径，不取工作模式或原 IDE 当前目录。"""
    path = tmp_path / "benchmark.json"
    path.write_text(
        json.dumps({"dataset_dir": "data", "output_dir": "results", "task_ids": ["sample"]})
    )
    loaded = load_benchmark_config(path)
    assert loaded.dataset_dir == (tmp_path / "data").resolve()
    assert loaded.output_dir == (tmp_path / "results").resolve()


def test_benchmark_entry_ignores_daily_work_configuration(tmp_path, monkeypatch, prepared):
    """默认校准入口无需模型 Key，也不会因日常 review 输入缺失而启动失败。"""
    from repoharness.evaluation import app as evaluation_app

    root = dataset(tmp_path)
    for name in list(__import__("os").environ):
        if name.startswith("REPOHARNESS_"):
            monkeypatch.delenv(name, raising=False)
    (tmp_path / ".env").write_text(
        "REPOHARNESS_TASK_MODE=review\nREPOHARNESS_WORKSPACE=missing\nREPOHARNESS_EVAL_TASK=missing\n"
    )
    spec = config(root, operation="calibrate")
    (tmp_path / "benchmark-fix.json").write_text(spec.model_dump_json())
    monkeypatch.setattr(
        evaluation_app,
        "BenchmarkRunner",
        lambda cfg, model=None: BenchmarkRunner(cfg, adapter=Adapter(root)),
    )
    assert evaluation_app.main(tmp_path) == 0
