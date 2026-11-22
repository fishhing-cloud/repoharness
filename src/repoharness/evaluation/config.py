"""评测入口独立配置：数据、任务和重复次数不进入三种工作模式的 Settings。"""

import json
import re
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from repoharness.context.schemas import ContextConfig
from repoharness.contracts import ReliabilityConfig


class ReviewEvaluationConfig(BaseModel):
    """配置独立的 Review 评分；人工默认不花费 API，模型判断必须显式开启。"""

    model_config = ConfigDict(extra="forbid")
    matching: Literal["manual", "llm"] = "manual"
    environment: Literal["lazy", "prepare"] = "lazy"
    decisions_dir: Path | None = None
    judge_model: str | None = None
    max_judge_attempts: int = Field(default=2, ge=1, le=3)
    # 裁判可单独设置输出额度；未配置时沿用原模型连接配置。
    max_judge_output_tokens: int | None = Field(default=None, gt=0)


class BenchmarkConfig(BaseModel):
    """描述一次固定评测；默认校准只检查环境与参考补丁，不调用模型。"""

    model_config = ConfigDict(extra="forbid")
    mode: Literal["fix", "review"] = "fix"
    dataset_dir: Path
    task_ids: list[str] = Field(min_length=1)
    operation: Literal["calibrate", "run", "score"] = "calibrate"
    repeats: int = Field(default=1, ge=1, le=10)
    seed: int = 42
    output_dir: Path
    environment_cache: Path | None = None
    predictions: dict[str, list[Path]] = Field(default_factory=dict)
    docker_backend: Literal["auto", "native", "wsl"] = "auto"
    wsl_distro: str = "Ubuntu"
    max_output_tokens: int = Field(default=8192, gt=0)
    max_rounds: int = Field(default=64, gt=0)
    max_tool_calls: int = Field(default=128, gt=0)
    max_completion_corrections: int = Field(default=2, ge=0, le=8)
    review: ReviewEvaluationConfig = Field(default_factory=ReviewEvaluationConfig)
    reliability: ReliabilityConfig = Field(default_factory=ReliabilityConfig)
    variant: str = Field(default="RepoHarness", min_length=1, max_length=100)
    context: ContextConfig = Field(default_factory=ContextConfig)

    @field_validator("task_ids")
    @classmethod
    def valid_ids(cls, values: list[str]) -> list[str]:
        """任务 ID 只能是目录名，不能利用配置越过数据目录。"""
        if len(set(values)) != len(values) or any(
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,159}", value) or value in {".", ".."}
            for value in values
        ):
            raise ValueError("task_ids 必须是互不重复的普通任务目录名")
        return values

    @model_validator(mode="after")
    def score_inputs(self) -> Self:
        """评分已有工件时，每个任务每次重复都必须有明确输入，防止静默少跑。"""
        if self.operation == "score":
            if set(self.predictions) != set(self.task_ids) or any(
                len(self.predictions.get(task, [])) != self.repeats for task in self.task_ids
            ):
                raise ValueError("score 的 predictions 必须为每个 task_id 提供 repeats 份运行目录")
        elif self.predictions:
            raise ValueError("predictions 仅供 score 使用")
        return self


def load_benchmark_config(path: Path) -> BenchmarkConfig:
    """有界读取独立 JSON，所有相对路径都相对于该配置文件，不依赖 IDE 当前目录。"""
    with path.open("rb") as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("评测配置不能超过64 KiB")
    data = json.loads(raw.decode("utf-8-sig"))
    base = path.resolve().parent

    def absolute(value: str) -> Path:
        """统一数据、工件和缓存路径；不在加载阶段下载或创建环境。"""
        result = Path(value).expanduser()
        return (result if result.is_absolute() else base / result).resolve()

    for name in ("dataset_dir", "output_dir", "environment_cache"):
        if data.get(name) is not None:
            data[name] = absolute(data[name])
    if isinstance(data.get("predictions"), dict):
        data["predictions"] = {
            key: [absolute(value) for value in values]
            for key, values in data["predictions"].items()
        }
    if isinstance(data.get("review"), dict) and data["review"].get("decisions_dir"):
        data["review"]["decisions_dir"] = absolute(data["review"]["decisions_dir"])
    return BenchmarkConfig.model_validate(data)
