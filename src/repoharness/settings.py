"""Read configuration once, away from runtime and tool code."""

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

from repoharness.contracts import RuntimeConfig


@dataclass(frozen=True)
class Settings:
    api_key: str = field(repr=False)
    workspace: Path
    model: str = "qwen-plus"
    base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    max_rounds: int = 32
    max_tool_calls: int = 64


def load_settings(project_dir: Path) -> Settings:
    # Reading .env does not change the process environment or expose the key in logs.
    values = dotenv_values(project_dir / ".env")

    def get(name: str, default: str = "") -> str:
        return os.getenv(name) or values.get(name) or default

    api_key = get("REPOHARNESS_API_KEY").strip()
    if not api_key or api_key == "replace-me":
        raise ValueError("请打开项目根目录的 .env，填写 REPOHARNESS_API_KEY 后再运行 main.py。")
    workspace = Path(get("REPOHARNESS_WORKSPACE", ".")).expanduser()
    if not workspace.is_absolute():
        workspace = project_dir / workspace
    workspace = workspace.resolve()
    if not workspace.is_dir():
        raise ValueError("REPOHARNESS_WORKSPACE 必须指向一个已存在的文件夹。")
    limits = RuntimeConfig(
        max_rounds=int(get("REPOHARNESS_MAX_ROUNDS", "32")),
        max_tool_calls=int(get("REPOHARNESS_MAX_TOOL_CALLS", "64")),
    )
    return Settings(
        api_key=api_key,
        workspace=workspace,
        model=get("REPOHARNESS_MODEL", "qwen-plus"),
        base_url=get("REPOHARNESS_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
        max_rounds=limits.max_rounds,
        max_tool_calls=limits.max_tool_calls,
    )
