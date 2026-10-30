import json

from repoharness.contracts import ToolCall
from repoharness.tools.list_files import ListFilesTool
from repoharness.tools.read_file import ReadFileTool
from repoharness.tools.registry import ToolRegistry
from repoharness.tools.search_text import SearchTextTool


def execute(tool, arguments):
    return ToolRegistry([tool]).execute(
        ToolCall(id="one", name=tool.definition.name, arguments=json.dumps(arguments))
    )


def test_listing_discovers_files_without_exposing_env(tmp_path):
    (tmp_path / "source").mkdir()
    (tmp_path / "readme.md").write_text("hello", encoding="utf-8")
    (tmp_path / ".env").write_text("private", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    result = execute(ListFilesTool(tmp_path), {})
    assert result.ok
    entries = result.output["entries"]
    assert {entry["path"] for entry in entries} == {"source", "readme.md"}


def test_search_returns_file_and_line_but_skips_secrets_and_build_dirs(tmp_path):
    (tmp_path / "sample.py").write_text("header\nneedle = 1\n", encoding="utf-8")
    (tmp_path / ".env").write_text("needle-secret", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "ignored.txt").write_text("needle", encoding="utf-8")
    result = execute(SearchTextTool(tmp_path), {"query": "needle"})
    assert result.ok
    assert result.output["matches"] == [{"path": "sample.py", "line": 2, "text": "needle = 1"}]


def test_all_file_tools_reject_escape(tmp_path):
    for tool in (ListFilesTool(tmp_path), ReadFileTool(tmp_path), SearchTextTool(tmp_path)):
        arguments = {"file_path" if isinstance(tool, ReadFileTool) else "path": ".."}
        if tool.definition.name == "search_text":
            arguments["query"] = "anything"
        assert execute(tool, arguments).error_type == "permission_denied"


def test_secret_file_cannot_be_read_or_searched_explicitly(tmp_path):
    (tmp_path / ".env").write_text("actual-secret", encoding="utf-8")
    for tool in (ReadFileTool(tmp_path), SearchTextTool(tmp_path)):
        arguments = {"file_path" if isinstance(tool, ReadFileTool) else "path": ".env"}
        if tool.definition.name == "search_text":
            arguments["query"] = "actual"
        assert execute(tool, arguments).error_type == "permission_denied"


def test_search_limit_is_reported(tmp_path):
    (tmp_path / "sample.py").write_text("needle\nneedle\nneedle", encoding="utf-8")
    result = execute(SearchTextTool(tmp_path), {"query": "needle", "max_matches": 1})
    payload = result.output
    assert len(payload["matches"]) == 1
    assert payload["limit_reached"] is True
