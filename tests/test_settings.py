import pytest

from repoharness.settings import load_settings


@pytest.fixture(autouse=True)
def clean_settings(monkeypatch):
    for name in (
        "DASHSCOPE_API_KEY",
        "REPOHARNESS_API_KEY",
        "REPOHARNESS_API_FORMAT",
        "REPOHARNESS_MODEL",
        "REPOHARNESS_BASE_URL",
        "REPOHARNESS_WORKSPACE",
        "REPOHARNESS_MAX_ROUNDS",
        "REPOHARNESS_MAX_TOOL_CALLS",
        "REPOHARNESS_TASK_MODE",
        "REPOHARNESS_RUNS_DIR",
        "REPOHARNESS_TASK_CONFIG",
        "REPOHARNESS_DOCKER_BACKEND",
        "REPOHARNESS_WSL_DISTRO",
        "REPOHARNESS_REVIEW_CONFIG",
        "REPOHARNESS_FIX_CONFIG",
        "REPOHARNESS_MAX_COMPLETION_CORRECTIONS",
    ):
        monkeypatch.delenv(name, raising=False)


def configure(tmp_path, *, api_format="openai", **values):
    lines = ["REPOHARNESS_MODEL=test-model", "REPOHARNESS_BASE_URL=https://example.invalid/v1"]
    if api_format is not None:
        lines.append(f"REPOHARNESS_API_FORMAT={api_format}")
    lines.extend(f"{key}={value}" for key, value in values.items())
    (tmp_path / ".env").write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_env_workspace_is_relative_to_project_not_process_directory(tmp_path, monkeypatch):
    workspace = tmp_path / "code"
    workspace.mkdir()
    configure(tmp_path, REPOHARNESS_API_KEY="test-only", REPOHARNESS_WORKSPACE="code")
    monkeypatch.chdir(tmp_path.parent)
    settings = load_settings(tmp_path)
    assert settings.workspace == workspace.resolve()
    assert "test-only" not in repr(settings)


def test_process_environment_overrides_dotenv(tmp_path, monkeypatch):
    configure(tmp_path, REPOHARNESS_API_KEY="file-key", REPOHARNESS_MODEL="file-model")
    monkeypatch.setenv("REPOHARNESS_API_KEY", "env-key")
    monkeypatch.setenv("REPOHARNESS_MODEL", "env-model")
    settings = load_settings(tmp_path)
    assert settings.api_key == "env-key"
    assert settings.model == "env-model"


def test_generic_api_key_is_required(tmp_path):
    configure(tmp_path, REPOHARNESS_API_KEY="")
    with pytest.raises(ValueError, match="REPOHARNESS_API_KEY"):
        load_settings(tmp_path)


def test_generic_key_takes_precedence_over_legacy_key(tmp_path):
    configure(tmp_path, REPOHARNESS_API_KEY="generic-key", DASHSCOPE_API_KEY="old-key")
    assert load_settings(tmp_path).api_key == "generic-key"


def test_legacy_key_does_not_replace_required_generic_key(tmp_path):
    configure(tmp_path, DASHSCOPE_API_KEY="old-key")
    with pytest.raises(ValueError, match="REPOHARNESS_API_KEY"):
        load_settings(tmp_path)


def test_anthropic_requires_an_explicit_model(tmp_path):
    configure(
        tmp_path, api_format="anthropic", REPOHARNESS_API_KEY="test-only", REPOHARNESS_MODEL=""
    )
    with pytest.raises(ValueError, match="REPOHARNESS_MODEL"):
        load_settings(tmp_path)


def test_anthropic_settings_use_explicit_native_url(tmp_path):
    configure(
        tmp_path,
        api_format="anthropic",
        REPOHARNESS_API_KEY="test-only",
        REPOHARNESS_MODEL="test-claude",
        REPOHARNESS_BASE_URL="https://api.anthropic.com/v1",
    )
    settings = load_settings(tmp_path)
    assert settings.api_format == "anthropic"
    assert settings.base_url == "https://api.anthropic.com/v1"
    assert settings.model == "test-claude"


@pytest.mark.parametrize("api_format", [None, "", "unknown"])
def test_missing_or_unknown_format_is_an_error_not_a_silent_default(tmp_path, api_format):
    configure(tmp_path, api_format=api_format, REPOHARNESS_API_KEY="test-only")
    with pytest.raises(ValueError, match="REPOHARNESS_API_FORMAT"):
        load_settings(tmp_path)


def test_review_input_path_is_relative_to_project(tmp_path):
    """审查输入使用配置文件路径，不依赖 IDE 当前工作目录。"""
    configure(
        tmp_path,
        REPOHARNESS_API_KEY="test-only",
        REPOHARNESS_REVIEW_CONFIG="review-input.json",
        REPOHARNESS_TASK_MODE="review",
    )
    assert load_settings(tmp_path).review_config_path == (tmp_path / "review-input.json").resolve()


@pytest.mark.parametrize("mode", ["normal", "fix"])
def test_inactive_review_config_is_ignored(tmp_path, mode):
    """保留 .env 中审查输入也不会在其他模式加载 Review。"""
    configure(
        tmp_path,
        REPOHARNESS_API_KEY="test-only",
        REPOHARNESS_REVIEW_CONFIG="missing-review-input.json",
        REPOHARNESS_FIX_CONFIG="fix-input.json",
        REPOHARNESS_TASK_MODE=mode,
    )
    settings = load_settings(tmp_path)
    assert settings.task_mode == mode
    assert settings.review_config_path is None


def test_default_mode_is_normal_and_unused_execution_config_is_ignored(tmp_path):
    """未填写模式时默认只读查询，不要求旧测试配置存在。"""
    configure(
        tmp_path,
        REPOHARNESS_API_KEY="test-only",
        REPOHARNESS_TASK_CONFIG="missing-tests.json",
    )
    settings = load_settings(tmp_path)
    assert settings.task_mode == "normal"
    assert settings.task_config_path is None


def test_review_mode_requires_explicit_input(tmp_path):
    """明确选择审查却不提供输入时立即提示，不能降级成普通聊天。"""
    configure(tmp_path, REPOHARNESS_API_KEY="test-only", REPOHARNESS_TASK_MODE="review")
    with pytest.raises(ValueError, match="REPOHARNESS_REVIEW_CONFIG"):
        load_settings(tmp_path)


def test_unknown_task_mode_is_rejected(tmp_path):
    """拼错模式不会悄悄选择某个任务。"""
    configure(tmp_path, REPOHARNESS_API_KEY="test-only", REPOHARNESS_TASK_MODE="other")
    with pytest.raises(ValueError, match="REPOHARNESS_TASK_MODE"):
        load_settings(tmp_path)
