"""独立评测编排：数据集转换、共用工作执行、独立评分和结果汇总。"""

import json
import random
import time
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from repoharness.contracts import RunResult, TaskMode
from repoharness.environments.schemas import EnvironmentError
from repoharness.environments.session import TaskEnvironment
from repoharness.evaluation.config import BenchmarkConfig
from repoharness.evaluation.datasets import (
    BenchmarkCase,
    DatasetAdapter,
    dataset_adapter,
)
from repoharness.evaluation.reporting import save_summary
from repoharness.execution.config import TaskConfig
from repoharness.execution.docker_cli import DockerCLI
from repoharness.sessions.artifacts import write_json
from repoharness.settings import ModelSettings, Settings
from repoharness.tasks.runner import RunArtifact, build_task_session
from repoharness.tools.base import ToolError
from repoharness.workspaces.copy_workspace import create_workspace


def load_artifact(directory: Path) -> RunArtifact:
    """读取已有工作工件，不恢复模型、不执行 Agent，也不把日志中的消息交给评分器。"""
    with (directory / "run.json").open("rb") as stream:
        raw = stream.read(32 * 1024 * 1024 + 1)
    if len(raw) > 32 * 1024 * 1024:
        raise ValueError("运行工件超过32 MiB")
    data = json.loads(raw.decode("utf-8"))
    mode = data.get("task_mode")
    if mode not in {"normal", "review", "fix"}:
        raise ValueError("工件缺少合法工作模式")
    result = RunResult.model_validate(
        {
            key: value
            for key, value in data.items()
            if key in RunResult.model_fields and key not in {"messages", "incomplete_responses"}
        }
    )
    if result.tool_success_count is None:
        # 旧工件仅在消息中的结果数与计数严格一致时恢复，避免混入其他 turn 的调用。
        outcomes = []
        for message in data.get("messages", []):
            if message.get("role") != "tool":
                continue
            content = message.get("content")
            if isinstance(content, str):
                try:
                    content = json.loads(content)
                except ValueError:
                    break
            if not isinstance(content, dict) or type(content.get("ok")) is not bool:
                break
            outcomes.append(content["ok"])
        else:
            if len(outcomes) == result.tool_counts:
                result.tool_success_count = sum(outcomes)
    configuration = json.loads((directory / "run-config.json").read_text(encoding="utf-8"))
    execution = TaskConfig.model_validate(configuration["execution"])
    return RunArtifact(directory.resolve(), cast(TaskMode, mode), result, execution)


def usage(result: RunResult) -> dict[str, int | None]:
    """累加实际 API usage；任一调用缺失时总值保持未知，另由原始日志解释。"""
    output: dict[str, int | None] = {}
    for name in ("input_tokens", "output_tokens"):
        values = [getattr(item, name) for item in result.usages]
        output[name] = (
            sum(value for value in values if value is not None)
            if values and all(value is not None for value in values)
            else None
        )
        output["known_" + name] = sum(value for value in values if value is not None)
    output["unknown_attempts"] = sum(
        item.input_tokens is None or item.output_tokens is None for item in result.usages
    )
    return output


class BenchmarkRunner:
    """三种评测操作共用数据集协议；run 复用日常任务执行服务，不调用交互聊天。"""

    def __init__(
        self,
        config: BenchmarkConfig,
        *,
        model: ModelSettings | None = None,
        adapter: DatasetAdapter | None = None,
    ) -> None:
        """模型仅用于 run；校准和已有工件评分均不需要 API Key。"""
        if config.operation == "run" and model is None:
            raise ValueError("run 操作需要模型连接配置")
        self.config = config
        self.model = model
        self.adapter = adapter or dataset_adapter(
            config.dataset, config.dataset_dir, review=config.review, model=model
        )
        self.directory = config.output_dir / uuid4().hex
        self.cache = config.environment_cache or config.output_dir / "environment-cache"

    def cli(self) -> DockerCLI:
        """按评测配置选择 Docker 后端，不依赖工作入口的 .env 模式。"""
        return DockerCLI(self.config.docker_backend, self.config.wsl_distro)

    def _work_settings(self, case: BenchmarkCase, output: Path) -> Settings:
        """只把公开任务和连接参数映射为普通 Settings，没有隐藏测试或标签字段。"""
        assert self.model is not None
        return Settings(
            api_key=self.model.api_key,
            api_format=self.model.api_format,
            model=self.model.model,
            base_url=self.model.base_url,
            workspace=case.repo,
            task_mode=case.mode,
            fix_config_path=case.fix_input,
            review_config_path=case.review_input,
            runs_dir=output / "agent",
            environment_cache=self.cache,
            auto_environment=True,
            docker_backend=self.config.docker_backend,
            wsl_distro=self.config.wsl_distro,
            max_output_tokens=self.config.max_output_tokens,
            max_rounds=self.config.max_rounds,
            max_tool_calls=self.config.max_tool_calls,
            max_completion_corrections=self.config.max_completion_corrections,
            reliability=self.config.reliability,
        )

    def _execute(self, case: BenchmarkCase, output: Path, row: dict[str, Any]) -> RunArtifact:
        """先准备环境再发起 Agent 请求；环境耗时与 Agent 执行耗时分别记录。"""
        session = build_task_session(
            self._work_settings(case, output),
            execution_config=case.execution,
            environment_hint=case.environment,
            origin="benchmark",
        )
        row["agent_run_dir"] = str(session.workspace.run_dir)
        try:
            if case.prepare_environment:
                session.prepare_environment()
        finally:
            row["environment_seconds"] = round(session.environment.total_seconds, 3)
        prepared_seconds = session.environment.total_seconds
        started = time.monotonic()
        artifact = session.run(case.prompt)
        extra_environment = session.environment.total_seconds - prepared_seconds
        row["agent_seconds"] = round(max(0, time.monotonic() - started - extra_environment), 3)
        row["environment_seconds"] = round(session.environment.total_seconds, 3)
        return artifact

    def _calibrate(self, case: BenchmarkCase, output: Path, row: dict[str, Any]) -> dict[str, Any]:
        """不创建模型，用同一个环境服务准备公共代码，再将答案只交给独立评分器。"""
        workspace = create_workspace(case.repo, output / "preparation")
        environment = TaskEnvironment(
            workspace,
            case.execution,
            hint=case.environment,
            cache=self.cache,
            automatic=True,
            cli_factory=self.cli,
        )
        try:
            prepared = environment.prepare() if case.prepare_environment else environment.config
        finally:
            row["environment_seconds"] = round(environment.total_seconds, 3)
        return self.adapter.calibrate(case, prepared, output / "evaluation", self.cli())

    def run(self) -> dict[str, Any]:
        """打散固定任务顺序，每次保存部分结果；错误不中途消失，用户取消则停止后续任务。"""
        jobs = [
            (task, repeat)
            for task in self.config.task_ids
            for repeat in range(1, self.config.repeats + 1)
        ]
        random.Random(self.config.seed).shuffle(jobs)
        self.directory.mkdir(parents=True, exist_ok=False)
        snapshot = self.config.model_dump(mode="json")
        snapshot["model"] = (
            {"model": self.model.model, "api_format": self.model.api_format} if self.model else None
        )
        task_mode = "review" if self.config.dataset == "reviewbench" else "fix"
        write_json(self.directory / f"benchmark-{task_mode}.json", snapshot)
        write_json(
            self.directory / "schedule.json",
            [{"task_id": task, "repeat": repeat} for task, repeat in jobs],
        )
        rows: list[dict[str, Any]] = []
        for task_id, repeat in jobs:
            output = self.directory / task_id / f"repeat-{repeat:02d}"
            output.mkdir(parents=True)
            row: dict[str, Any] = {
                "task_id": task_id,
                "repeat": repeat,
                "operation": self.config.operation,
                "status": "running",
                "resolved": None,
                "output": str(output),
                "task_mode": "review" if self.config.dataset == "reviewbench" else "fix",
                "variant": self.config.variant,
            }
            started = time.monotonic()
            print(
                f"[{len(rows) + 1}/{len(jobs)}] {task_id} | {self.config.operation} | {repeat}",
                flush=True,
            )
            try:
                case = self.adapter.load(task_id)
                row["task_mode"] = case.mode
                row["environment_policy"] = "prepare" if case.prepare_environment else "lazy"
                if any(
                    self.directory.resolve().is_relative_to(source.resolve())
                    or self.cache.resolve().is_relative_to(source.resolve())
                    for source in (case.repo, *case.additional_sources)
                ):
                    raise ValueError("评测输出和缓存必须位于原仓库之外")
                if self.config.operation == "calibrate":
                    row.update(
                        model_rounds=0,
                        tool_calls=0,
                        tool_success_count=0,
                        tool_success_rate=None,
                        usage={"input_tokens": 0, "output_tokens": 0},
                    )
                    row.update(self._calibrate(case, output, row))
                else:
                    artifact = (
                        self._execute(case, output, row)
                        if self.config.operation == "run"
                        else load_artifact(self.config.predictions[task_id][repeat - 1])
                    )
                    row.update(
                        agent_run_dir=str(artifact.run_dir),
                        runtime_status=artifact.result.status,
                        model_rounds=artifact.result.rounds,
                        **artifact.result.tool_metrics(),
                        usage=usage(artifact.result),
                        reliability=artifact.result.reliability_metrics(),
                    )
                    if artifact.result.status == "interrupted":
                        raise KeyboardInterrupt
                    if artifact.result.status == "artifact_error":
                        raise ValueError("工作运行工件不完整，无法评分")
                    evaluated = self.adapter.evaluate(
                        case, artifact, output / "evaluation", self.cli()
                    )
                    row.update(evaluated)
            except KeyboardInterrupt:
                row.update(status="interrupted", error_type="interrupted")
            except (EnvironmentError, ToolError) as error:
                row.update(
                    status="environment_error",
                    error_type=getattr(
                        error, "code", getattr(error, "error_type", "environment_error")
                    ),
                    reason=str(error),
                )
            except Exception as error:
                row.update(
                    status="evaluation_error", error_type=type(error).__name__, reason=str(error)
                )
            finally:
                row["total_seconds"] = round(time.monotonic() - started, 3)
                rows.append(row)
                write_json(output / "result.json", row)
                summary = save_summary(self.directory, self.config.operation, rows, len(jobs))
            if row["status"] == "interrupted":
                break
        return summary
