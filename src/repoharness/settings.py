"""Read configuration once, away from runtime and tool code."""

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, cast

from dotenv import dotenv_values

from repoharness.contracts import RuntimeConfig

ApiFormat = Literal["openai", "anthropic"]


@dataclass(frozen=True)
class Settings:
    api_key: str = field(repr=False)
    workspace: Path
    api_format: ApiFormat
    model: str
    base_url: str
    max_rounds: int = 32
    max_tool_calls: int = 64


def load_settings(project_dir: Path) -> Settings:
    values = dotenv_values(project_dir / ".env")

    def get(name: str, default: str = "") -> str:
        return os.getenv(name) or values.get(name) or default

    api_format = get("REPOHARNESS_API_FORMAT").strip().lower()
    if api_format not in {"openai", "anthropic"}:
        raise ValueError("请在 .env 中显式填写 REPOHARNESS_API_FORMAT=openai 或 anthropic。")
    # Keep the user's generic key name; accept the old Qwen key for compatibility.
    api_key = get("REPOHARNESS_API_KEY").strip()
    if not api_key:
        raise ValueError("请打开项目根目录的.env，填写 REPOHARNESS_API_KEY。")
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
    model = get("REPOHARNESS_MODEL").strip()
    if not model:
        raise ValueError("Anthropic 格式需要在 REPOHARNESS_MODEL 中填写服务支持的模型名称。")
    base_url = get("REPOHARNESS_BASE_URL").strip()
    if not base_url:
        raise ValueError("请在 .env 中显式填写 REPOHARNESS_BASE_URL。")
    return Settings(
        api_key=api_key,
        workspace=workspace,
        model=model,
        base_url=base_url,
        max_rounds=limits.max_rounds,
        max_tool_calls=limits.max_tool_calls,
        api_format=cast(ApiFormat, api_format),
    )

if __name__ == '__main__':
    project_dir = (Path.cwd()).resolve()
    load_settings(project_dir)