"""The program is interactive; no subcommands or command-line flags are needed."""

import json
import runpy
from pathlib import Path

import pytest
from repoharness import app
from repoharness.contracts import ModelResponse, ToolCall
from tests.fakes import ScriptedModel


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
        "REPOHARNESS_FIX_CONFIG",
        "REPOHARNESS_DOCKER_BACKEND",
        "REPOHARNESS_WSL_DISTRO",
    ):
        monkeypatch.delenv(name, raising=False)


def configured_project(tmp_path):
    (tmp_path / ".env").write_text(
        "REPOHARNESS_API_KEY=test-only\nREPOHARNESS_API_FORMAT=openai\nREPOHARNESS_MODEL=test-model\nREPOHARNESS_BASE_URL=https://example.invalid/v1\n",
        encoding="utf-8",
    )
    (tmp_path / "sample.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    return tmp_path


def use_scripted_model(monkeypatch, responses):
    model = ScriptedModel(responses)
    monkeypatch.setattr("repoharness.tasks.runner.ModelClient", lambda **kwargs: model)
    return model


def feed_input(monkeypatch, prompts):
    prompts = iter(prompts)
    monkeypatch.setattr("builtins.input", lambda _: next(prompts))


def test_interactive_follow_up_retains_previous_tools_and_answer(tmp_path, monkeypatch, capsys):
    project = configured_project(tmp_path)
    model = use_scripted_model(
        monkeypatch,
        [
            ModelResponse(
                tool_calls=[
                    ToolCall(
                        id="read-1",
                        name="read_file",
                        arguments=json.dumps({"file_path": "sample.py"}),
                    )
                ],
                finish_reason="tool_calls",
            ),
            ModelResponse(content="This file adds two numbers."),
            ModelResponse(content="The previous file is sample.py."),
        ],
    )
    feed_input(monkeypatch, ["Read sample.py", "Which file did you just read?", "exit"])
    assert app.main(project) == 0
    output = capsys.readouterr().out
    assert "read_file" in output
    assert "The previous file is sample.py." in output
    follow_up = model.requests[2][0]
    assert any(m.role == "tool" and "return a + b" in m.content.output for m in follow_up)
    assert any(
        m.role == "assistant" and m.content == "This file adds two numbers." for m in follow_up
    )
    assert follow_up[-1].content == "Which file did you just read?"


def test_clear_starts_fresh_context(tmp_path, monkeypatch, capsys):
    project = configured_project(tmp_path)
    model = use_scripted_model(
        monkeypatch, [ModelResponse(content="first answer"), ModelResponse(content="second answer")]
    )
    feed_input(monkeypatch, ["first question", "clear", "second question", "exit"])
    assert app.main(project) == 0
    assert [m.role for m in model.requests[1][0]] == ["system", "user"]
    assert model.requests[1][0][-1].content == "second question"


def test_blank_line_and_exit_do_not_call_model(tmp_path, monkeypatch):
    project = configured_project(tmp_path)
    model = use_scripted_model(monkeypatch, [])
    feed_input(monkeypatch, [" ", "exit"])
    assert app.main(project) == 0
    assert model.requests == []


def test_missing_key_explains_config_file_without_network(tmp_path, capsys):
    (tmp_path / ".env").write_text("REPOHARNESS_API_FORMAT=openai\n", encoding="utf-8")
    assert app.main(tmp_path) == 2
    output = capsys.readouterr().out
    assert ".env" in output
    assert "REPOHARNESS_API_KEY" in output


def test_root_main_passes_its_own_directory_without_arguments(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    received = []
    monkeypatch.setattr(app, "main", lambda project_dir: received.append(project_dir) or 0)
    with pytest.raises(SystemExit) as raised:
        runpy.run_path(str(root / "main.py"), run_name="__main__")
    assert raised.value.code == 0
    assert received == [root]


def test_eof_exits_cleanly(tmp_path, monkeypatch):
    project = configured_project(tmp_path)
    use_scripted_model(monkeypatch, [])

    def end(_):
        raise EOFError

    monkeypatch.setattr("builtins.input", end)
    assert app.main(project) == 0


def test_app_passes_explicit_format_to_single_model_client(tmp_path, monkeypatch):
    configured_project(tmp_path)
    (tmp_path / ".env").write_text(
        "REPOHARNESS_API_KEY=test-only\nREPOHARNESS_API_FORMAT=anthropic\n"
        "REPOHARNESS_MODEL=test-claude\nREPOHARNESS_BASE_URL=https://api.anthropic.com/v1\n",
        encoding="utf-8",
    )
    model = ScriptedModel([ModelResponse(content="native format selected")])
    selected = []

    def native_model(**kwargs):
        selected.append(kwargs)
        return model

    monkeypatch.setattr("repoharness.tasks.runner.ModelClient", native_model)
    feed_input(monkeypatch, ["hello", "exit"])
    assert app.main(tmp_path) == 0
    assert selected[0]["api_format"] == "anthropic"
    assert selected[0]["model"] == "test-claude"
    assert selected[0]["base_url"] == "https://api.anthropic.com/v1"
    assert len(model.requests) == 1
