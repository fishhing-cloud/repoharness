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
    assert read(registry, {"path": "sample.txt"}).output == "你好abcdef"
    limited = read(registry, {"path": "sample.txt", "max_chars": 3})
    assert limited.ok
    assert limited.output.startswith("你好a\n[truncated")


@pytest.mark.parametrize("path", ["../outside.txt", "../../outside.txt"])
def test_parent_escape_is_denied(tmp_path, path):
    result = read(ToolRegistry([ReadFileTool(tmp_path)]), {"path": path})
    assert not result.ok
    assert result.error_type == "permission_denied"


def test_absolute_escape_is_denied(tmp_path):
    outside = tmp_path.parent / "outside.txt"
    outside.write_text("private", encoding="utf-8")
    result = read(ToolRegistry([ReadFileTool(tmp_path)]), {"path": str(outside)})
    assert result.error_type == "permission_denied"


def test_symlink_escape_is_denied(tmp_path):
    outside = tmp_path.parent / "outside-link.txt"
    outside.write_text("private", encoding="utf-8")
    link = tmp_path / "link.txt"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("Creating symlinks requires Windows developer mode or privileges.")
    assert read(ToolRegistry([ReadFileTool(tmp_path)]), {"path": "link.txt"}).error_type == (
        "permission_denied"
    )


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"path": ""},
        {"path": 123},
        {"path": "x", "unexpected": True},
        {"path": "x", "max_chars": 0},
        {"path": "x", "max_chars": "3"},
    ],
)
def test_parameter_schema_is_enforced(tmp_path, arguments):
    result = read(ToolRegistry([ReadFileTool(tmp_path)]), arguments)
    assert result.error_type == "invalid_arguments"


def test_missing_file_returns_observation(tmp_path):
    result = read(ToolRegistry([ReadFileTool(tmp_path)]), {"path": "missing"})
    assert result.error_type == "execution_error"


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
