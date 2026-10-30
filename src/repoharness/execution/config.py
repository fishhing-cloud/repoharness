"""定义由用户提供、模型不能修改的测试入口和文件编辑范围。"""

import json
from pathlib import Path
from typing import Annotated, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

Argument = Annotated[str, StringConstraints(min_length=1, max_length=4096, pattern=r"^[^\x00]+$")]


class TestEntry(BaseModel):
    """保存可信测试框架命令；内部评测直接使用，工作工具只能调整公开测试范围。"""

    model_config = ConfigDict(extra="forbid", frozen=True)
    argv: tuple[Argument, ...] = Field(min_length=1, max_length=64)
    timeout_seconds: int = Field(default=120, ge=1, le=900)


class TaskConfig(BaseModel):
    """保存可信测试配置、镜像和允许编辑的相对文件模式。"""

    model_config = ConfigDict(extra="forbid", frozen=True)
    image: str = Field(default="repoharness-tests:py312", min_length=1, max_length=256)
    editable_patterns: tuple[str, ...] = ("*.py", "**/*.py")
    protected_patterns: tuple[str, ...] = ()
    tests: dict[str, TestEntry] = Field(default_factory=dict)
    test_timeout_seconds: int = Field(default=120, ge=1, le=900)
    memory_mb: int = Field(default=512, ge=128, le=2048)
    cpus: float = Field(default=1, gt=0, le=4)
    pids_limit: int = Field(default=128, ge=16, le=256)
    work_mb: int = Field(default=128, ge=64, le=4096)
    reports: tuple[str, ...] = ()

    @field_validator("reports")
    @classmethod
    def validate_reports(cls, names: tuple[str, ...]) -> tuple[str, ...]:
        """只允许固定报告文件名；容器只能写入本次独立工件目录。"""
        import re

        if len(names) > 8 or any(
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", name) for name in names
        ):
            raise ValueError("reports 只接受最多8个普通文件名")
        if len(set(names)) != len(names):
            raise ValueError("报告文件名不能重复")
        return names

    @model_validator(mode="after")
    def validate_entries(self) -> Self:
        """拒绝选项式镜像名和过长入口名，避免把配置误解释为 Docker 参数。"""
        if self.image.startswith("-") or any(char.isspace() for char in self.image):
            raise ValueError("image 必须是一个明确的 Docker 镜像引用")
        if any(not name or len(name) > 80 for name in self.tests):
            raise ValueError("测试入口名必须为 1 到 80 个字符")
        return self


def load_task_config(path: Path | None) -> TaskConfig:
    """在应用启动时加载可信 JSON；未配置时不提供任何可执行测试入口。"""
    if path is None:
        return TaskConfig()
    if not path.is_file() or path.stat().st_size > 65536:
        raise ValueError("REPOHARNESS_TASK_CONFIG 必须是小于 64 KiB 的可信 JSON 文件")
    return TaskConfig.model_validate(json.loads(path.read_text(encoding="utf-8-sig")))
