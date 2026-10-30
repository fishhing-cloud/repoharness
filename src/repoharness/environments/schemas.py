"""定义环境准备输入和可审计构建计划，不依赖模型或工具循环。"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class EnvironmentHint(BaseModel):
    """保存人或数据集提供的环境信息，不接受补丁、隐藏测试或模型凭据。"""

    model_config = ConfigDict(extra="forbid")
    repo: str | None = None
    image: str | None = None
    base_commit: str | None = None
    environment_setup_commit: str | None = None
    version: str | None = None
    python_version: str | None = None
    base_image: str | None = None
    project_root: str = "."
    system_packages: list[str] = Field(default_factory=list)
    install_commands: list[list[str]] = Field(default_factory=list)
    test_command: list[str] | None = None
    use_repository_dockerfile: bool = True

    @field_validator("image", "base_image")
    @classmethod
    def image_reference(cls, value: str | None) -> str | None:
        """镜像仅作为 Docker 参数，不接受选项、空白或控制字符。"""
        import re

        if value is not None and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./:@+-]{0,255}", value):
            raise ValueError("image 必须是完整的普通镜像引用")
        return value

    @field_validator("project_root")
    @classmethod
    def relative_root(cls, value: str) -> str:
        """项目目录必须位于仓库内，不允许切换到宿主其他目录。"""
        from pathlib import PurePosixPath

        path = PurePosixPath(value.replace("\\", "/"))
        if path.is_absolute() or ".." in path.parts or ":" in str(path):
            raise ValueError("project_root 必须是仓库内的相对目录")
        return str(path)

    @field_validator("base_commit", "environment_setup_commit")
    @classmethod
    def commit_sha(cls, value: str | None) -> str | None:
        """下载只接受固定 SHA，避免环境准备期间分支漂移。"""
        import re

        if value is not None and not re.fullmatch(r"[0-9a-f]{40}", value):
            raise ValueError("commit 必须是完整的40位 SHA")
        return value


class EnvironmentPlan(BaseModel):
    """记录发现依据、安装命令、运行约束和尚未解决的环境要求。"""

    model_config = ConfigDict(extra="forbid")
    language: str
    base_image: str
    project_root: str = "."
    python_version: str | None = None
    install_commands: list[list[str]] = Field(default_factory=list)
    repair_packages: list[str] = Field(default_factory=list)
    test_command: list[str]
    collect_command: list[str] | None = None
    python_paths: list[str] = Field(default_factory=list)
    install_project: bool = False
    package_modules: list[str] = Field(default_factory=list)
    system_packages: list[str] = Field(default_factory=list)
    evidence: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    unresolved: list[str] = Field(default_factory=list)


class EnvironmentError(RuntimeError):
    """表示准备失败；保留工件路径，不能将其计为模型修复失败。"""

    def __init__(self, code: str, message: str, report: str = "") -> None:
        """只向调用方提供分类和日志位置，不携带宿主凭据。"""
        super().__init__(message + (f"；记录：{report}" if report else ""))
        self.code = code
        self.report = report
