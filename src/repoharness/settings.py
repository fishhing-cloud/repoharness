"""Read configuration once, away from runtime and tool code."""

import os
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, cast

from dotenv import dotenv_values

from repoharness.context.schemas import ContextConfig
from repoharness.contracts import ReliabilityConfig, RuntimeConfig, TaskMode
from repoharness.integrations.github.schemas import GitHubSettings, GitHubTarget

ApiFormat = Literal["openai", "anthropic"]


@dataclass(frozen=True)
class Settings:
    """保存模型设置与任务边界；密钥不参与 repr，目标仓库与运行副本分开配置。"""

    api_key: str = field(repr=False)
    workspace: Path
    api_format: ApiFormat
    model: str
    base_url: str
    max_output_tokens: int = 8192
    max_rounds: int = 64
    max_tool_calls: int = 128
    task_mode: TaskMode = "normal"
    runs_dir: Path | None = None
    task_config_path: Path | None = None
    docker_backend: Literal["auto", "native", "wsl"] = "auto"
    wsl_distro: str = "Ubuntu"
    review_config_path: Path | None = None
    max_completion_corrections: int = 2
    fix_config_path: Path | None = None
    auto_environment: bool = True
    environment_config: Path | None = None
    environment_cache: Path | None = None
    reliability: ReliabilityConfig = field(default_factory=ReliabilityConfig)
    context: ContextConfig = field(default_factory=ContextConfig)
    github: GitHubSettings | None = None


@dataclass(frozen=True)
class ModelSettings:
    """工作与评测共用模型连接设置，密钥仅在宿主内存中使用。"""

    api_key: str = field(repr=False)
    api_format: ApiFormat
    model: str
    base_url: str
    max_output_tokens: int = 8192


def load_model_settings(
    project_dir: Path, *, values: Mapping[str, str | None] | None = None
) -> ModelSettings:
    """只校验模型连接，不要求工作目录、工作模式或 Issue 文件。"""
    values = dotenv_values(project_dir / ".env") if values is None else values

    def get(name: str) -> str:
        """进程设置覆盖文件设置；不向日志导出完整配置。"""
        return (os.getenv(name) or values.get(name) or "").strip()

    api_format = get("REPOHARNESS_API_FORMAT").lower()
    if api_format not in {"openai", "anthropic"}:
        raise ValueError("请在 .env 中显式填写 REPOHARNESS_API_FORMAT=openai 或 anthropic。")
    api_key = get("REPOHARNESS_API_KEY")
    if not api_key:
        raise ValueError("请打开项目根目录的 .env，填写 REPOHARNESS_API_KEY。")
    model, base_url = get("REPOHARNESS_MODEL"), get("REPOHARNESS_BASE_URL")
    if not model or not base_url:
        raise ValueError("请填写 REPOHARNESS_MODEL 和 REPOHARNESS_BASE_URL。")
    output_tokens = int(get("REPOHARNESS_MAX_OUTPUT_TOKENS") or "8192")
    if output_tokens <= 0:
        raise ValueError("REPOHARNESS_MAX_OUTPUT_TOKENS 必须大于零")
    return ModelSettings(api_key, cast(ApiFormat, api_format), model, base_url, output_tokens)


def load_settings(project_dir: Path) -> Settings:
    """加载 .env 与进程覆盖，提前校验模式和运行目录，真实密钥只留在宿主内存。"""
    values = dotenv_values(project_dir / ".env")

    def get(name: str, default: str = "") -> str:
        """读取显式进程设置，其次使用本项目配置和给定默认值。"""
        return os.getenv(name) or values.get(name) or default

    connection = load_model_settings(project_dir, values=values)
    github_url = get("REPOHARNESS_GITHUB_URL").strip()
    github = None
    if github_url:
        github = GitHubSettings(
            target=GitHubTarget.parse(github_url),
            token=get("REPOHARNESS_GITHUB_TOKEN").strip(),
            ref=get("REPOHARNESS_GITHUB_REF").strip() or None,
            timeout=float(get("REPOHARNESS_GITHUB_TIMEOUT_SECONDS", "120")),
            history_depth=int(get("REPOHARNESS_GITHUB_HISTORY_DEPTH", "256")),
        )
    workspace = Path(get("REPOHARNESS_WORKSPACE", ".")).expanduser()
    if not workspace.is_absolute():
        workspace = project_dir / workspace
    workspace = workspace.resolve()
    if not workspace.is_dir():
        raise ValueError("REPOHARNESS_WORKSPACE 必须指向一个已存在的文件夹。")
    context = ContextConfig(
        history_trigger_tokens=int(get("REPOHARNESS_CONTEXT_HISTORY_TRIGGER_TOKENS", "48000")),
        recent_tool_batches=int(get("REPOHARNESS_CONTEXT_RECENT_TOOL_BATCHES", "4")),
        max_input_tokens=int(get("REPOHARNESS_CONTEXT_MAX_INPUT_TOKENS", "160000")),
        model_context_tokens=int(get("REPOHARNESS_MODEL_CONTEXT_TOKENS", "1000000")) or None,
        tool_result_chars=int(get("REPOHARNESS_TOOL_RESULT_CHARS", "6000")),
        test_result_chars=int(get("REPOHARNESS_TEST_RESULT_CHARS", "4000")),
    )
    context.input_limit(connection.max_output_tokens)
    limits = RuntimeConfig(
        max_rounds=int(get("REPOHARNESS_MAX_ROUNDS", "64")),
        max_tool_calls=int(get("REPOHARNESS_MAX_TOOL_CALLS", "128")),
        max_completion_corrections=int(get("REPOHARNESS_MAX_COMPLETION_CORRECTIONS", "2")),
        reliability=ReliabilityConfig(
            max_model_retries=int(get("REPOHARNESS_MAX_MODEL_RETRIES", "2")),
            model_timeout_seconds=float(get("REPOHARNESS_MODEL_TIMEOUT_SECONDS", "120")),
            max_incomplete_recoveries=int(get("REPOHARNESS_MAX_INCOMPLETE_RECOVERIES", "1")),
            max_elapsed_seconds=float(get("REPOHARNESS_MAX_ELAPSED_SECONDS", "1800")) or None,
        ),
    )
    mode = get("REPOHARNESS_TASK_MODE", "normal").strip().lower()
    if github is not None:
        mode = github.target.mode
    if mode not in {"normal", "review", "fix"}:
        raise ValueError("REPOHARNESS_TASK_MODE 必须是 normal、review 或 fix")
    backend = get("REPOHARNESS_DOCKER_BACKEND", "auto").strip().lower()
    if backend not in {"auto", "native", "wsl"}:
        raise ValueError("REPOHARNESS_DOCKER_BACKEND 必须是 auto、native 或 wsl")
    runs_dir = Path(
        get(
            "REPOHARNESS_RUNS_DIR",
            str(Path(tempfile.gettempdir()) / "repoharness-runs"),
        )
    ).expanduser()
    if not runs_dir.is_absolute():
        runs_dir = project_dir / runs_dir
    # 普通查询不加载执行配置，允许保留 .env 中暂时不用的测试设置。
    config_value = get("REPOHARNESS_TASK_CONFIG").strip() if mode != "normal" else ""
    config_path = Path(config_value).expanduser() if config_value else None
    if config_path is not None and not config_path.is_absolute():
        config_path = project_dir / config_path
    review_value = (
        get("REPOHARNESS_REVIEW_CONFIG").strip() if mode == "review" and github is None else ""
    )
    review_path = Path(review_value).expanduser() if review_value else None
    if review_path is not None and not review_path.is_absolute():
        review_path = project_dir / review_path
    if mode == "review" and review_path is None and github is None:
        raise ValueError("review 模式必须填写 REPOHARNESS_REVIEW_CONFIG。")
    # Fix 与 Review 分别加载自己的输入；切换模式时忽略未启用的配置。
    fix_value = get("REPOHARNESS_FIX_CONFIG").strip() if mode == "fix" and github is None else ""
    fix_path = Path(fix_value).expanduser() if fix_value else None
    if fix_path is not None and not fix_path.is_absolute():
        fix_path = project_dir / fix_path
    if mode == "fix" and fix_path is None and github is None:
        raise ValueError("fix 模式必须填写 REPOHARNESS_FIX_CONFIG。")
    auto_value = get("REPOHARNESS_AUTO_ENV", "1").strip().lower()
    if auto_value not in {"0", "1", "true", "false"}:
        raise ValueError("REPOHARNESS_AUTO_ENV 必须为 1 或 0")
    environment_value = get("REPOHARNESS_ENVIRONMENT_CONFIG").strip()
    environment_path = Path(environment_value).expanduser() if environment_value else None
    if environment_path is not None and not environment_path.is_absolute():
        environment_path = project_dir / environment_path
    cache_value = get("REPOHARNESS_ENV_CACHE").strip()
    cache_path = Path(cache_value).expanduser() if cache_value else None
    if cache_path is not None and not cache_path.is_absolute():
        cache_path = project_dir / cache_path
    return Settings(
        api_key=connection.api_key,
        workspace=workspace,
        model=connection.model,
        base_url=connection.base_url,
        max_output_tokens=connection.max_output_tokens,
        max_rounds=limits.max_rounds,
        max_tool_calls=limits.max_tool_calls,
        api_format=connection.api_format,
        task_mode=cast(TaskMode, mode),
        runs_dir=runs_dir.resolve(),
        task_config_path=config_path.resolve() if config_path else None,
        docker_backend=cast(Literal["auto", "native", "wsl"], backend),
        wsl_distro=get("REPOHARNESS_WSL_DISTRO", "Ubuntu"),
        review_config_path=review_path.resolve() if review_path else None,
        fix_config_path=fix_path.resolve() if fix_path else None,
        max_completion_corrections=limits.max_completion_corrections,
        auto_environment=auto_value in {"1", "true"},
        environment_config=environment_path,
        environment_cache=cache_path,
        reliability=limits.reliability,
        context=context,
        github=github,
    )
