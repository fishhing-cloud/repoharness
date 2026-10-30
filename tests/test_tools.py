import json
from pathlib import Path

import pytest
from repoharness.contracts import ToolCall
from repoharness.tools.read_file import ReadFileTool
from repoharness.tools.registry import ToolRegistry


def read(registry, arguments):
    return registry.execute(ToolCall(id="read", name="read_file", arguments=json.dumps(arguments)))


def test_read_file_and_truncation(tmp_path):
    (tmp_path / "sample.txt").write_text("你好abcdef", encoding="utf-8")
    registry = ToolRegistry([ReadFileTool(tmp_path)])
    assert read(registry, {"file_path": "sample.txt"}).output == "你好abcdef"
    limited = read(registry, {"file_path": "sample.txt", "max_chars": 3})
    assert limited.ok
    assert limited.output.startswith("你好a\n[truncated")


@pytest.mark.parametrize("path", ["../outside.txt", "../../outside.txt"])
def test_parent_escape_is_denied(tmp_path, path):
    result = read(ToolRegistry([ReadFileTool(tmp_path)]), {"file_path": path})
    assert not result.ok
    assert result.error_type == "permission_denied"


def test_absolute_escape_is_denied(tmp_path):
    outside = tmp_path.parent / "outside.txt"
    outside.write_text("private", encoding="utf-8")
    result = read(ToolRegistry([ReadFileTool(tmp_path)]), {"file_path": str(outside)})
    assert result.error_type == "permission_denied"


def test_symlink_escape_is_denied(tmp_path):
    outside = tmp_path.parent / "outside-link.txt"
    outside.write_text("private", encoding="utf-8")
    link = tmp_path / "link.txt"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("Creating symlinks requires Windows developer mode or privileges.")
    assert read(ToolRegistry([ReadFileTool(tmp_path)]), {"file_path": "link.txt"}).error_type == (
        "permission_denied"
    )


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"file_path": ""},
        {"file_path": 123},
        {"file_path": "x", "unexpected": True},
        {"file_path": "x", "max_chars": 0},
        {"file_path": "x", "max_chars": "3"},
    ],
)
def test_parameter_schema_is_enforced(tmp_path, arguments):
    result = read(ToolRegistry([ReadFileTool(tmp_path)]), arguments)
    assert result.error_type == "invalid_arguments"


def test_missing_file_returns_observation(tmp_path):
    result = read(ToolRegistry([ReadFileTool(tmp_path)]), {"file_path": "missing"})
    assert result.error_type == "file_not_found"


def test_duplicate_tool_registration_is_rejected(tmp_path):
    tool = ReadFileTool(tmp_path)
    with pytest.raises(ValueError, match="Duplicate"):
        ToolRegistry([tool, tool])


def test_definitions_are_not_shared_mutable_state(tmp_path):
    registry = ToolRegistry([ReadFileTool(tmp_path)])
    registry.definitions()[0].parameters.clear()
    assert "properties" in registry.definitions()[0].parameters


def test_invalid_workspace_is_rejected(tmp_path):
    with pytest.raises(ValueError):
        ReadFileTool(Path(tmp_path / "missing"))


def test_schema_is_built_once_at_registration(tmp_path, monkeypatch):
    from repoharness.tools.read_file import ReadFileArgs

    calls = []
    original = ReadFileArgs.model_json_schema

    def schema(*args, **kwargs):
        calls.append(None)
        return original(*args, **kwargs)

    monkeypatch.setattr(ReadFileArgs, "model_json_schema", schema)
    registry = ToolRegistry([ReadFileTool(tmp_path)])
    registry.definitions()
    registry.definitions()
    assert len(calls) == 1
    # The caller still receives an independent snapshot of definitions.
    registry.definitions()[0].parameters.clear()
    assert "properties" in registry.definitions()[0].parameters


def test_tool_execution_reads_current_file_instead_of_caching_old_result(tmp_path):
    path = tmp_path / "source.py"
    path.write_text("before", encoding="utf-8")
    registry = ToolRegistry([ReadFileTool(tmp_path)])
    arguments = '{"file_path":"source.py"}'
    first = registry.execute(ToolCall(id="first", name="read_file", arguments=arguments))
    path.write_text("after", encoding="utf-8")
    second = registry.execute(ToolCall(id="second", name="read_file", arguments=arguments))
    assert first.ok and first.output == "before"
    assert second.ok and second.output == "after"
