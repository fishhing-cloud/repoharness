"""针对真实退化场景验证回读、共享状态和候选证据保护。"""

import hashlib
import json

import pytest

from repoharness.context.manager import ContextManager
from repoharness.context.results import ResultStore, json_text
from repoharness.context.schemas import ContextConfig, ProgressItem
from repoharness.context.state import TaskContextState
from repoharness.contracts import Message, ModelResponse, ToolCall, ToolResult
from repoharness.tasks.runner import build_task_session
from repoharness.tools.base import ToolError
from repoharness.tools.read_tool_result import ReadToolResultTool
from repoharness.tools.task_state import TaskStateTool
from tests.fakes import ScriptedModel
from tests.test_context_integration import settings_for


def append_batch(history, call, result):
    """按运行时格式追加一个完整调用批次。"""
    history.extend(
        [
            Message(role="assistant", tool_calls=[call]),
            Message(role="tool", tool_call_id=call.id, content=result),
        ]
    )


def context(tmp_path, mode="review", api_format="openai"):
    """以相同预算构造两类任务的状态与上下文。"""
    state = TaskContextState(mode, {"workspace_version": "v1", "head_version": "head"})
    store = ResultStore(
        tmp_path,
        ContextConfig(history_trigger_tokens=2000, max_input_tokens=20000, recent_tool_batches=1),
    )
    return ContextManager(
        store, api_format=api_format, max_output_tokens=1024, task_state=state, max_rounds=64
    ), state


def source_call(mode, identifier="source", path="a.py"):
    """为两类任务创建合法文件观察。"""
    if mode == "review":
        return ToolCall(
            id=identifier,
            name="read_review_file",
            arguments=json.dumps(
                {
                    "path": path,
                    "side": "head",
                    "start_line": 1,
                    "end_line": 100,
                }
            ),
        ), ToolResult(
            ok=True,
            output={
                "id": "ev-" + identifier,
                "path": path,
                "side": "head",
                "start_line": 1,
                "end_line": 100,
                "snapshot_version": "head",
                "quote": "code\n" * 1000,
            },
        )
    return ToolCall(
        id=identifier,
        name="read_file",
        arguments=json.dumps(
            {
                "file_path": path,
                "start_line": 1,
            }
        ),
    ), ToolResult(ok=True, output="code\n" * 1000)


def test_reread_pages_fit_full_envelope_and_reconstruct_unicode(tmp_path):
    """引号、反斜线和 Unicode 的转义计入包装，续页拼接仍恢复逐字原文。"""
    ctx, _ = context(tmp_path)
    original = '中文🙂 "quoted" \\ path\n' * 1000
    root = ctx.store.persist(
        ToolCall(id="original", name="read_review_file"),
        ToolResult(ok=True, output={"quote": original}),
    )
    reader = ReadToolResultTool(ctx.store)
    offset, parts = 0, []
    while True:
        page = reader.invoke(
            {"result_id": root, "section": "quote", "offset": offset, "max_chars": 8000}
        )
        result = ToolResult(ok=True, output=page)
        assert len(json_text(result.model_dump(mode="json"))) <= 6000
        ctx.observe(ToolCall(id=f"page-{offset}", name="read_tool_result"), result)
        assert page["result_id"] == root
        parts.append(page["content"])
        if page["next_offset"] is None:
            break
        assert page["next_offset"] > offset
        offset = page["next_offset"]
    assert "".join(parts) == original
    assert len(ctx.store.entries) == 1 and not ctx.previews


def test_reread_history_points_to_original_section_and_offset(tmp_path):
    """历史整理回读页时沿用源 ID，不创建页的页。"""
    ctx, _ = context(tmp_path)
    root = ctx.store.persist(
        ToolCall(id="original", name="git_diff"),
        ToolResult(ok=True, output={"diff": "x" * 15000}),
    )
    page = ReadToolResultTool(ctx.store).invoke(
        {"result_id": root, "section": "diff", "offset": 1200, "max_chars": 8000}
    )
    call = ToolCall(id="page", name="read_tool_result")
    raw = [Message(role="user", content="goal")]
    result = ToolResult(ok=True, output=page)
    ctx.observe(call, result)
    append_batch(raw, call, result)
    ctx.prepare(raw, [])
    ctx.observe_usage(None)
    for i in range(3):
        action = ToolCall(id=f"later-{i}", name="read_file")
        output = ToolResult(ok=True, output="z" * 5000)
        ctx.observe(action, output)
        append_batch(raw, action, output)
    view = ctx.prepare(raw, [])
    ref = view[2].content.output
    assert ref["history_compacted"] and ref["result_id"] == root
    assert ref["section"] == "diff" and ref["offset"] == 1200
    assert all(entry["tool"] != "read_tool_result" for entry in ctx.store.entries.values())


def test_legacy_archived_page_resolves_to_checked_original(tmp_path):
    """旧的嵌套工件仍能还原源节与偏移，每一跳都受哈希检查。"""
    ctx, _ = context(tmp_path)
    original = "0123456789" * 30
    root = ctx.store.persist(
        ToolCall(id="original", name="read_review_file"),
        ToolResult(ok=True, output={"quote": original}),
    )
    page = ctx.store.read(root, "quote", 20, 40)
    document = {
        "tool": "read_tool_result",
        "arguments": {},
        "result": ToolResult(ok=True, output=page).model_dump(mode="json"),
    }
    raw = json_text(document).encode()
    filename = "legacy.json"
    (ctx.store.directory / filename).write_bytes(raw)
    ctx.store.entries["tool-result-999"] = {
        "file": filename,
        "tool": "read_tool_result",
        "sha256": hashlib.sha256(raw).hexdigest(),
    }
    actual = ctx.store.read("tool-result-999", "quote", 3, 12)
    assert actual["result_id"] == root and actual["offset"] == 23
    assert actual["content"] == original[23:35]


@pytest.mark.parametrize("mode", ["fix", "review"])
@pytest.mark.parametrize("api_format", ["openai", "anthropic"])
def test_active_source_restores_after_compaction_without_changing_history(
    tmp_path, mode, api_format
):
    """相同整理策略下，候选关联能恢复已整理材料，关闭后再次释放正文。"""
    ctx, state = context(tmp_path, mode, api_format)
    raw = [Message(role="user", content="goal")]
    call, result = source_call(mode)
    ctx.observe(call, result)
    append_batch(raw, call, result)
    ctx.prepare(raw, [])
    ctx.observe_usage(None)
    for i in range(3):
        action, output = source_call(mode, f"other-{i}", f"other-{i}.py")
        ctx.observe(action, output)
        append_batch(raw, action, output)
    compacted = ctx.prepare(raw, [])
    assert compacted[2].content.output["history_compacted"]
    TaskStateTool(state).invoke(
        {
            "items": [
                {
                    "id": "candidate",
                    "summary": "investigate issue",
                    "status": "confirmed",
                    "source_ids": ["source-001"],
                }
            ]
        }
    )
    restored = ctx.prepare(raw, [])
    assert restored[2].content == ctx.previews.get(call.id, result)
    assert raw[2].content == result
    TaskStateTool(state).invoke(
        {"items": [{"id": "candidate", "summary": "ruled out", "status": "dismissed"}]}
    )
    assert ctx.prepare(raw, [])[2].content.output["history_compacted"]


def test_source_catalogue_can_query_older_material_and_deduplicate(tmp_path):
    """完整索引能查询窗口外材料，同版本同范围读取复用来源 ID。"""
    _, state = context(tmp_path)
    for i in range(12):
        state.observe(*source_call("review", f"read-{i}", f"file-{i}.py"))
    state.observe(*source_call("review", "again", "file-0.py"))
    page = TaskStateTool(state).invoke({"path": "file-0.py"})
    assert page["total_sources"] == 1 and page["sources"][0]["id"] == "source-001"
    before = dict(state.notes)
    with pytest.raises(ToolError, match="未登记"):
        state.update_notes([ProgressItem(id="bad", summary="fake", source_ids=["not-read"])])
    assert state.notes == before


def test_edit_invalidates_pinned_file_and_old_test_but_keeps_other_file(tmp_path):
    """文件修改使其关联候选等待复核，其他文件材料继续有效。"""
    _, state = context(tmp_path, "fix")
    state.observe(*source_call("fix", "a", "a.py"))
    state.observe(*source_call("fix", "b", "b.py"))
    state.update_notes([ProgressItem(id="issue", summary="candidate", source_ids=["source-001"])])
    state.observe(
        ToolCall(id="tests", name="run_tests"),
        ToolResult(
            ok=True,
            output={
                "entry": "pytest",
                "ok": True,
                "exit_code": 0,
                "workspace_version": "v1",
            },
        ),
    )
    state.observe(
        ToolCall(id="edit", name="edit_file"),
        ToolResult(
            ok=True,
            output={
                "path": "a.py",
                "workspace_version": "v2",
            },
        ),
    )
    assert state.snapshot()["model_notes"][0]["needs_recheck"]
    assert "a" not in state.protected_calls() and "tests" not in state.protected_calls()
    assert state.sources.resolve("b") == "source-002"
    assert state.snapshot()["current_version_test_status"] == "unverified"
    state.update_notes(
        [ProgressItem(id="issue", summary="fixed", status="resolved", source_ids=["source-001"])]
    )
    stored = TaskStateTool(state).invoke({})["stored_notes"]
    assert stored[0]["status"] == "resolved" and stored[0]["source_ids"] == ["source-001"]


@pytest.mark.parametrize("mode,tool", [("fix", "submit_fix"), ("review", "submit_findings")])
def test_failed_submission_preserves_arguments_fields_and_repair_phase(tmp_path, mode, tool):
    """Fix/Review 共用草稿回读和修正状态；成功提交后清除待修正事项。"""
    ctx, state = context(tmp_path, mode)
    args = {"summary": "draft", "findings": [{"title": "candidate"}], "limitations": [["bad"]]}
    call = ToolCall(id="submit", name=tool, arguments=json.dumps(args))
    failure = ToolResult(
        ok=False,
        error_type="invalid_arguments",
        output={
            "issues": [{"field": "limitations.0", "type": "string_type"}],
            "message": "repair this field",
        },
    )
    ctx.observe(call, failure)
    pending = state.snapshot()["pending_submission"]
    assert state.snapshot()["phase"] == "repair"
    assert pending["issues"][0]["field"] == "limitations.0"
    ref = pending["draft_arguments"]
    recovered = ReadToolResultTool(ctx.store).invoke(ref)
    assert recovered["content"] == args
    ctx.observe(
        ToolCall(id="resubmit", name=tool),
        ToolResult(
            ok=True,
            output={
                "accepted": True,
                "workspace_version": "v1",
            },
        ),
    )
    assert state.snapshot()["pending_submission"] is None
    assert state.snapshot()["phase"] == "finalize"


def test_diff_progress_does_not_treat_a_gap_as_full_review(tmp_path):
    """覆盖区间必须连续才标记原文已取得，不把它升级为审查正确性结论。"""
    _, state = context(tmp_path)
    for offset, text, next_offset in [(0, "123", 3), (6, "789", None)]:
        state.observe(
            ToolCall(
                id=str(offset),
                name="git_diff",
                arguments=json.dumps(
                    {
                        "path": "a.py",
                        "offset": offset,
                    }
                ),
            ),
            ToolResult(ok=True, output={"path": "a.py", "diff": text, "next_offset": next_offset}),
        )
    assert not state.file_progress()[0]["retrieval_complete"]
    state.observe(
        ToolCall(id="gap", name="git_diff", arguments='{"offset":3}'),
        ToolResult(ok=True, output={"path": "a.py", "diff": "456", "next_offset": 6}),
    )
    assert state.file_progress()[0]["retrieval_complete"]
    assert not state.file_progress()[0]["review_confirmed"]


def test_shared_work_entry_registers_state_and_preserves_notes(tmp_path, monkeypatch):
    """正常入口共享同一状态实例，工具更新在下一次模型请求可见且原仓库完整。"""
    settings = settings_for(tmp_path)
    model = ScriptedModel(
        [
            ModelResponse(
                tool_calls=[
                    ToolCall(
                        id="read",
                        name="read_file",
                        arguments=json.dumps(
                            {
                                "file_path": "module.py",
                                "start_line": 1,
                                "end_line": 3,
                            }
                        ),
                    )
                ],
                finish_reason="tool_calls",
            ),
            ModelResponse(
                tool_calls=[
                    ToolCall(
                        id="note",
                        name="task_state",
                        arguments=json.dumps(
                            {
                                "items": [
                                    {
                                        "id": "n1",
                                        "summary": "observed value",
                                        "source_ids": ["source-001"],
                                    }
                                ],
                            }
                        ),
                    )
                ],
                finish_reason="tool_calls",
            ),
            ModelResponse(content="done"),
        ]
    )
    monkeypatch.setattr("repoharness.tasks.runner.ModelClient", lambda **kwargs: model)
    session = build_task_session(settings)
    artifact = session.run("read the code")
    assert artifact.result.status == "completed" and artifact.result.tool_success_count == 2
    assert "observed value" in model.requests[2][0][-1].content
    assert session.workspace.original_unchanged()


def test_multiple_rereads_keep_the_original_source_pinned(tmp_path):
    """多页回读只保留最近页，同时始终保护最初签发材料的调用。"""
    ctx, state = context(tmp_path)
    call, result = source_call("review")
    ctx.observe(call, result)
    source = ctx.store.calls[call.id]
    state.update_notes([ProgressItem(id="candidate", summary="issue", source_ids=["source-001"])])
    for i in range(3):
        page = ReadToolResultTool(ctx.store).invoke(
            {"result_id": source, "section": "quote", "offset": i * 100, "max_chars": 100}
        )
        ctx.observe(
            ToolCall(id=f"page-{i}", name="read_tool_result"), ToolResult(ok=True, output=page)
        )
    assert call.id in state.protected_calls()
    assert "page-2" in state.protected_calls() and "page-0" not in state.protected_calls()
