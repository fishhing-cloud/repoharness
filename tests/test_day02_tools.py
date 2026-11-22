"""第二天验收：真实仓库工具、参数纠正、有限输出，以及失败后继续执行。"""

import json
import re

import pytest

from repoharness import app
from repoharness.contracts import ModelResponse, RuntimeConfig, ToolCall
from repoharness.runtime.loop import AgentRuntime
from repoharness.tools import workspace
from repoharness.tools.find_files import FindFilesTool
from repoharness.tools.list_files import ListFilesTool
from repoharness.tools.read_file import ReadFileTool
from repoharness.tools.registry import ToolRegistry
from repoharness.tools.search_text import SearchTextTool
from tests.fakes import ScriptedModel


@pytest.fixture
def repository(tmp_path):
    """创建含跨目录源码、中文、缓存、真实配置和二进制文件的小仓库。"""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "core.py").write_text(
        "# 中文说明\ndef total(values):\n    return sum(values)\n", encoding="utf-8", newline="\n"
    )
    (tmp_path / "entry.py").write_text("from src.core import total\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("total is the entry point\n", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET=never-visible", encoding="utf-8")
    (tmp_path / ".env.example").write_text("SECRET=placeholder", encoding="utf-8")
    (tmp_path / ".mypy_cache").mkdir()
    (tmp_path / ".mypy_cache" / "cache.py").write_text("total", encoding="utf-8")
    (tmp_path / "binary.bin").write_bytes(b"total\x00binary")
    (tmp_path / "legacy.txt").write_bytes(b"\xff\xfe")
    return tmp_path


@pytest.fixture
def registry(repository):
    """注册与真实应用一致的四个只读工具。"""
    return ToolRegistry(
        [
            ListFilesTool(repository),
            FindFilesTool(repository),
            ReadFileTool(repository),
            SearchTextTool(repository),
        ]
    )


def execute(registry, name, **arguments):
    """通过真实注册表分发，确保校验和错误转换也参与测试。"""
    return registry.execute(ToolCall(id="call", name=name, arguments=json.dumps(arguments)))


def action(call_id, name, **arguments):
    """构造带唯一调用 ID 的模型工具请求，用于驱动真实主循环。"""
    return ModelResponse(
        finish_reason="tool_calls",
        tool_calls=[ToolCall(id=call_id, name=name, arguments=json.dumps(arguments))],
    )


def test_read_inclusive_lines_with_numbers(registry):
    """分段读取保留原始行号，中文内容不会改变行计数。"""
    result = execute(
        registry, "read_file", file_path="src/core.py", start_line=2, end_line=3, line_numbers=True
    )
    assert result.ok
    assert result.output == "2: def total(values):\n3:     return sum(values)\n"


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_truncation_can_resume_without_missing_or_repeating_text(repository, registry, newline):
    """按照提示行列反复续读，最后可无损拼回包含中文和长行的原始文件。"""
    original = "你好abcdef\nsecond line\n末行".replace("\n", newline)
    (repository / "long.txt").write_bytes(original.encode("utf-8"))
    line = column = 1
    pieces = []
    for _ in range(30):
        result = execute(
            registry,
            "read_file",
            file_path="long.txt",
            max_chars=3,
            start_line=line,
            start_column=column,
        )
        assert result.ok
        marker = re.search(
            r"\n\[truncated; next_start_line=(\d+); next_start_column=(\d+)\]$", result.output
        )
        if not marker:
            pieces.append(result.output)
            break
        pieces.append(result.output[: marker.start()])
        line, column = map(int, marker.groups())
    else:
        pytest.fail("续读没有前进")
    assert "".join(pieces) == original


@pytest.mark.parametrize(
    "arguments",
    [
        {"start_line": 0},
        {"start_line": "2"},
        {"start_line": 4, "end_line": 2},
        {"line_numbers": "true"},
        {"start_column": 0},
        {"unexpected": 1},
    ],
)
def test_read_parameter_errors_are_actionable(registry, arguments):
    """错误包含参数字段和 schema 原因，模型可以据此修正调用。"""
    result = execute(registry, "read_file", file_path="src/core.py", **arguments)
    assert result.error_type == "invalid_arguments"
    details = result.output
    assert details["issues"]
    assert all("field" in issue and "type" in issue for issue in details["issues"])


@pytest.mark.parametrize(
    "name, arguments, expected",
    [
        ("read_file", {"file_path": "missing.py"}, "file_not_found"),
        ("read_file", {"file_path": "src"}, "is_directory"),
        ("list_files", {"path": "entry.py"}, "not_directory"),
        ("read_file", {"file_path": "src/core.py", "start_line": 999}, "invalid_range"),
        ("read_file", {"file_path": "src/core.py", "start_column": 999}, "invalid_range"),
        (
            "read_file",
            {"file_path": "src/core.py", "max_chars": 1, "line_numbers": True},
            "invalid_arguments",
        ),
        ("read_file", {"file_path": "binary.bin"}, "not_text_file"),
        ("read_file", {"file_path": "legacy.txt"}, "not_text_file"),
        ("search_text", {"path": "binary.bin", "query": "total"}, "not_text_file"),
        ("search_text", {"path": "missing", "query": "total"}, "file_not_found"),
        ("find_files", {"path": "missing", "pattern": "*.py"}, "file_not_found"),
        ("read_file", {"file_path": "entry.py:secret"}, "permission_denied"),
    ],
)
def test_expected_failures_have_specific_types(registry, name, arguments, expected):
    """常见文件与参数失败具有稳定类型，避免全部退化为 execution_error。"""
    result = execute(registry, name, **arguments)
    assert not result.ok
    assert result.error_type == expected
    assert result.output


@pytest.mark.parametrize(
    "name, extra",
    [
        ("read_file", {}),
        ("list_files", {}),
        ("find_files", {"pattern": "*"}),
        ("search_text", {"query": "total"}),
    ],
)
@pytest.mark.parametrize("path", ["..", ".env", ".ENV", ".env.local", ".git/config"])
def test_all_tools_share_workspace_and_private_file_boundary(registry, name, extra, path):
    """四个工具拒绝越界与受保护配置，不把拒绝伪装成无匹配。"""
    result = execute(
        registry, name, **{"file_path" if name == "read_file" else "path": path}, **extra
    )
    assert result.error_type == "permission_denied"
    assert "never-visible" not in json.dumps(result.output, ensure_ascii=False)


def test_directory_pagination_is_complete_and_has_no_false_next_page(repository, registry):
    """小页遍历全部可见条目，无重复、无遗漏，最后一页不谎报截断。"""
    offset = 0
    entries = []
    while True:
        result = execute(registry, "list_files", max_entries=2, offset=offset)
        assert result.ok
        payload = result.output
        entries.extend(entry["path"] for entry in payload["entries"])
        if payload["next_offset"] is None:
            assert payload["limit_reached"] is False
            break
        offset = payload["next_offset"]
    assert entries == sorted(
        {"src", "entry.py", "README.md", "binary.bin", "legacy.txt", ".env.example"}
    )
    assert execute(registry, "list_files", offset=999).output["entries"] == []


def test_find_files_pattern_and_pagination_include_root_files(registry):
    """**/*.py 同时包含根目录和子目录源码，并跳过工具缓存目录。"""
    first = execute(registry, "find_files", pattern="**/*.py", max_results=1).output
    assert first["next_offset"] == 1
    second = execute(
        registry, "find_files", pattern="**/*.py", max_results=1, offset=first["next_offset"]
    ).output
    assert set(first["files"] + second["files"]) == {"entry.py", "src/core.py"}
    assert second["next_offset"] is None
    assert second["limit_reached"] is False


@pytest.mark.parametrize(
    "name, extra",
    [
        ("find_files", {}),
        ("search_text", {"query": "total"}),
    ],
)
@pytest.mark.parametrize("pattern", ["/absolute/*", "../*.py", ".", "C:/outside/*"])
def test_invalid_patterns_return_parameter_feedback(registry, name, extra, pattern):
    """非法文件模式得到可修正的参数错误，不触发宿主 Shell 或异常退出。"""
    assert execute(registry, name, pattern=pattern, **extra).error_type == "invalid_arguments"


def test_search_filters_case_and_continues_at_match_offset(registry):
    """按源码后缀忽略大小写搜索，翻页后仍保留准确文件和原始行号。"""
    first = execute(
        registry,
        "search_text",
        query="TOTAL",
        case_sensitive=False,
        pattern="*.py",
        max_matches=1,
    ).output
    second = execute(
        registry,
        "search_text",
        query="TOTAL",
        case_sensitive=False,
        pattern="*.py",
        offset=first["next_offset"],
    ).output
    assert first["limit_reason"] == "max_matches"
    matches = first["matches"] + second["matches"]
    assert {(item["path"], item["line"]) for item in matches} == {
        ("entry.py", 1),
        ("src/core.py", 2),
    }
    assert second["limit_reached"] is False


def test_search_reports_skipped_files_and_centers_long_snippets(repository, registry):
    """二进制和非 UTF-8 文件会被统计，长行末尾的匹配仍出现在代码片段中。"""
    (repository / "late.txt").write_text("x" * 2000 + "needle", encoding="utf-8")
    payload = execute(registry, "search_text", query="needle").output
    assert "needle" in payload["matches"][0]["text"]
    assert payload["skipped_files"]["not_text_file"] == 1
    assert payload["skipped_files"]["UnicodeDecodeError"] == 1


def test_scan_limit_and_no_match_are_distinct(registry):
    """扫描预算耗尽不等于仓库不存在目标，返回明确原因并要求缩小范围。"""
    limited = execute(registry, "search_text", query="absent", max_files=1).output
    assert limited["limit_reached"] and limited["limit_reason"] == "max_files"
    assert limited["next_offset"] is None
    complete = execute(registry, "search_text", query="absent", pattern="*.py").output
    assert complete["matches"] == [] and complete["limit_reached"] is False


def test_directory_traversal_budget_is_reported(registry, monkeypatch):
    """过大目录在共享遍历层受限，查找和搜索均明确报告不完整结果。"""
    monkeypatch.setattr(workspace, "MAX_SCAN_ENTRIES", 1)
    for name, extra in [("find_files", {"pattern": "*"}), ("search_text", {"query": "total"})]:
        result = execute(registry, name, **extra)
        assert result.ok
        assert result.output["limit_reason"] == "scan_limit"


def test_large_file_and_utf8_bom_are_handled(repository, registry):
    """超限源码返回大小错误，UTF-8 BOM 则被正常识别而不污染第一行内容。"""
    (repository / "huge.txt").write_bytes(b"x" * (workspace.MAX_READ_BYTES + 1))
    assert execute(registry, "read_file", file_path="huge.txt").error_type == "file_too_large"
    (repository / "bom.py").write_bytes("value = 1\n".encode("utf-8-sig"))
    assert execute(registry, "read_file", file_path="bom.py").output == "value = 1\n"


def test_parameter_errors_do_not_echo_sensitive_values(registry):
    """参数校验只报告字段和类型，不原样输出调用者放入错误参数的敏感值。"""
    result = execute(registry, "read_file", file_path="entry.py", max_chars="secret-value-123")
    assert result.error_type == "invalid_arguments"
    assert "secret-value-123" not in json.dumps(result.output, ensure_ascii=False)
    assert result.output["issues"][0]["field"] == "max_chars"


def test_failure_recovery_uses_real_tools_through_unchanged_runtime(repository, registry):
    """模拟模型先读错路径，再查找、搜索、读源码，验证真实循环可恢复并保持 ID 配对。"""
    model = ScriptedModel(
        [
            action("bad", "read_file", file_path="wrong.py"),
            action("find", "find_files", pattern="core.py"),
            action("search", "search_text", query="total", pattern="*.py"),
            action(
                "read",
                "read_file",
                file_path="src/core.py",
                start_line=2,
                end_line=3,
                line_numbers=True,
            ),
            ModelResponse(content="total 定义在 src/core.py:2，使用 sum 汇总参数。"),
        ]
    )
    result = AgentRuntime(model, registry, system_prompt="test", config=RuntimeConfig()).run(
        "定位 total"
    )
    assert result.status == "completed"
    assert result.tool_counts == 4
    results = [message for message in result.messages if message.role == "tool"]
    assert [message.tool_call_id for message in results] == ["bad", "find", "search", "read"]
    assert results[0].content.model_dump(mode="json")["error_type"] == "file_not_found"
    assert all(message.content.model_dump(mode="json")["ok"] for message in results[1:])
    assert "3:     return sum(values)" in results[-1].content.model_dump(mode="json")["output"]


def test_parameter_failure_can_be_corrected_in_next_round(registry):
    """校验失败仍进入 observation，下一轮使用正确参数可以继续完成任务。"""
    model = ScriptedModel(
        [
            action("bad", "read_file", file_path="entry.py", start_line=0),
            action("good", "read_file", file_path="entry.py", start_line=1),
            ModelResponse(content="已读取入口。"),
        ]
    )
    result = AgentRuntime(model, registry, system_prompt="test").run("读入口")
    assert result.status == "completed"
    feedback = model.requests[1][0][-1].content.model_dump(mode="json")
    assert feedback["error_type"] == "invalid_arguments"
    assert feedback["output"]["issues"][0]["field"] == "start_line"


def test_application_registers_fixed_tools(repository, monkeypatch):
    """默认普通模式注册仓库只读工具及公开结果回读工具，编辑和测试由对应任务模式装配。"""
    from repoharness.settings import Settings

    monkeypatch.setattr("repoharness.tasks.runner.ModelClient", lambda **kwargs: ScriptedModel([]))
    settings = Settings(
        api_format="openai",
        api_key="test",
        model="test",
        base_url="https://example.invalid",
        workspace=repository,
        max_rounds=32,
        max_tool_calls=64,
    )
    runtime = app.build_runtime(settings)
    assert {tool.name for tool in runtime.tools.definitions()} == {
        "list_files",
        "find_files",
        "search_text",
        "read_file",
        "read_tool_result",
        "task_state",
    }


def test_unicode_case_insensitive_match_keeps_original_snippet_position(repository, registry):
    """Unicode 大小写匹配使用原文坐标，长行中的真实命中不会被错误偏移截掉。"""
    (repository / "unicode.txt").write_text("ß" * 2000 + "NEEDLE", encoding="utf-8")
    result = execute(
        registry, "search_text", path="unicode.txt", query="needle", case_sensitive=False
    )
    assert result.ok
    assert "NEEDLE" in result.output["matches"][0]["text"]


def test_empty_file_has_valid_default_read_but_no_out_of_range_columns(repository, registry):
    """空文件默认返回空文本，越界起始列仍给出明确错误。"""
    (repository / "empty.txt").write_bytes(b"")
    assert execute(registry, "read_file", file_path="empty.txt").output == ""
    assert (
        execute(registry, "read_file", file_path="empty.txt", start_column=2).error_type
        == "invalid_range"
    )
