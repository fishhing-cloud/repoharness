import pytest

from repoharness.settings import load_settings


@pytest.fixture(autouse=True)
def clean_settings(monkeypatch):
    for name in (
        "DASHSCOPE_API_KEY",
        "REPOHARNESS_MODEL",
        "REPOHARNESS_BASE_URL",
        "REPOHARNESS_WORKSPACE",
        "REPOHARNESS_MAX_ROUNDS",
        "REPOHARNESS_MAX_TOOL_CALLS",
    ):
        monkeypatch.delenv(name, raising=False)


def test_env_workspace_is_relative_to_project_not_process_directory(tmp_path, monkeypatch):
    workspace = tmp_path / "code"
    workspace.mkdir()
    (tmp_path / ".env").write_text(
        "DASHSCOPE_API_KEY=test-only\nREPOHARNESS_WORKSPACE=code\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path.parent)
    settings = load_settings(tmp_path)
    assert settings.workspace == workspace.resolve()
    assert "test-only" not in repr(settings)


def test_process_environment_overrides_dotenv(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text(
        "DASHSCOPE_API_KEY=file-key\nREPOHARNESS_MODEL=file-model\n", encoding="utf-8"
    )
    monkeypatch.setenv("DASHSCOPE_API_KEY", "env-key")
    monkeypatch.setenv("REPOHARNESS_MODEL", "env-model")
    settings = load_settings(tmp_path)
    assert settings.api_key == "env-key"
    assert settings.model == "env-model"


def test_placeholder_is_not_a_real_key(tmp_path):
    (tmp_path / ".env").write_text("DASHSCOPE_API_KEY=replace-me\n", encoding="utf-8")
    with pytest.raises(ValueError, match="DASHSCOPE_API_KEY"):
        load_settings(tmp_path)
