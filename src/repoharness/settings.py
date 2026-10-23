"""Read configuration once, away from runtime and tool code."""

import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, cast

from dotenv import dotenv_values

from repoharness.contracts import RuntimeConfig, TaskMode

ApiFormat = Literal["openai", "anthropic"]


@dataclass(frozen=True)
class Settings:
    """保存模型设置与任务边界；密钥不参与 repr，目标仓库与运行副本分开配置。"""

    api_key: str = field(repr=False)
    workspace: Path
    api_format: ApiFormat
    model: str
    base_url: str
    max_rounds: int = 32
    max_tool_calls: int = 64
    task_mode: TaskMode = "normal"
    runs_dir: Path | None = None
    task_config_path: Path | None = None
    docker_backend: Literal["auto", "native", "wsl"] = "auto"
    wsl_distro: str = "Ubuntu"
    review_config_path: Path | None = None
    max_completion_corrections: int = 2
    fix_config_path: Path | None = None


def load_settings(project_dir: Path) -> Settings:
    """加载 .env 与进程覆盖，提前校验模式和运行目录，真实密钥只留在宿主内存。"""
    values = dotenv_values(project_dir / ".env")

    def get(name: str, default: str = "") -> str:
        """读取显式进程设置，其次使用本项目配置和给定默认值。"""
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
        max_completion_corrections=int(get("REPOHARNESS_MAX_COMPLETION_CORRECTIONS", "2")),
    )
    model = get("REPOHARNESS_MODEL").strip()
    if not model:
        raise ValueError("Anthropic 格式需要在 REPOHARNESS_MODEL 中填写服务支持的模型名称。")
    base_url = get("REPOHARNESS_BASE_URL").strip()
    if not base_url:
        raise ValueError("请在 .env 中显式填写 REPOHARNESS_BASE_URL。")
    mode = get("REPOHARNESS_TASK_MODE", "normal").strip().lower()
    if mode not in {"normal", "review", "fix"}:
        raise ValueError("REPOHARNESS_TASK_MODE 必须是 normal、review 或 fix")
    backend = get("REPOHARNESS_DOCKER_BACKEND", "auto").strip().lower()
    if backend not in {"auto", "native", "wsl"}:
        raise ValueError("REPOHARNESS_DOCKER_BACKEND 必须是 auto、native 或 wsl")
    runs_dir = Path(
        get("REPOHARNESS_RUNS_DIR", str(Path(tempfile.gettempdir()) / "repoharness-runs"))
    ).expanduser()
    if not runs_dir.is_absolute():
        runs_dir = project_dir / runs_dir
    # 普通查询不加载执行配置，允许保留 .env 中暂时不用的测试设置。
    config_value = get("REPOHARNESS_TASK_CONFIG").strip() if mode != "normal" else ""
    config_path = Path(config_value).expanduser() if config_value else None
    if config_path is not None and not config_path.is_absolute():
        config_path = project_dir / config_path
    review_value = get("REPOHARNESS_REVIEW_CONFIG").strip() if mode == "review" else ""
    review_path = Path(review_value).expanduser() if review_value else None
    if review_path is not None and not review_path.is_absolute():
        review_path = project_dir / review_path
    if mode == "review" and review_path is None:
        raise ValueError("review 模式必须填写 REPOHARNESS_REVIEW_CONFIG。")
    # Fix 与 Review 分别加载自己的输入；切换模式时忽略未启用的配置。
    fix_value = get("REPOHARNESS_FIX_CONFIG").strip() if mode == "fix" else ""
    fix_path = Path(fix_value).expanduser() if fix_value else None
    if fix_path is not None and not fix_path.is_absolute():
        fix_path = project_dir / fix_path
    if mode == "fix" and fix_path is None:
        raise ValueError("fix 模式必须填写 REPOHARNESS_FIX_CONFIG。")
    return Settings(
        api_key=api_key,
        workspace=workspace,
        model=model,
        base_url=base_url,
        max_rounds=limits.max_rounds,
        max_tool_calls=limits.max_tool_calls,
        api_format=cast(ApiFormat, api_format),
        task_mode=cast(TaskMode, mode),
        runs_dir=runs_dir.resolve(),
        task_config_path=config_path.resolve() if config_path else None,
        docker_backend=cast(Literal["auto", "native", "wsl"], backend),
        wsl_distro=get("REPOHARNESS_WSL_DISTRO", "Ubuntu"),
        review_config_path=review_path.resolve() if review_path else None,
        fix_config_path=fix_path.resolve() if fix_path else None,
        max_completion_corrections=limits.max_completion_corrections,
    )
