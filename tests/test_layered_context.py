"""验证跨轮整理、版本失效及协议配对。"""

import json

import pytest

from repoharness.context.manager import ContextManager
from repoharness.context.results import ResultStore
from repoharness.context.schemas import ContextConfig
from repoharness.context.state import TaskContextState
from repoharness.contracts import Message, ToolCall, ToolResult
from repoharness.models import anthropic_message_adapter, openai_message_adapter


def batch(identifier, output, *, ok=True, name="read_file"):
    call = ToolCall(id=identifier, name=name)
    result = ToolResult(ok=ok, output=output, error_type=None if ok else "read_failed")
    return (
        call,
        result,
        [
            Message(role="assistant", tool_calls=[call]),
            Message(role="tool", tool_call_id=identifier, content=result),
        ],
    )


@pytest.mark.parametrize("api_format", ["openai", "anthropic"])
def test_older_sent_result_compacts_without_changing_source_or_pairing(tmp_path, api_format):
    config = ContextConfig(
        max_input_tokens=5000, history_trigger_tokens=2000, recent_tool_batches=1
    )
    store = ResultStore(tmp_path, config)
    state = TaskContextState("review", {"base_version": "base", "head_version": "head"})
    manager = ContextManager(store, api_format=api_format, max_output_tokens=1024, task_state=state)
    raw = [Message(role="system", content="rules"), Message(role="user", content="goal")]
    for identifier in ("old", "new"):
        call, result, messages = batch(identifier, identifier * 1000)
        manager.observe(call, result)
        raw.extend(messages)
        view = manager.prepare(raw, [])
        if identifier == "old":
            manager.observe_usage(None)
    assert view[0:2] == raw[0:2]
    assert view[2] == raw[2] and view[4] == raw[4]
    assert view[5] == raw[5]
    assert isinstance(view[3].content, ToolResult)
    assert isinstance(raw[3].content, ToolResult)
    assert raw[3].content.output == "old" * 1000
    output = view[3].content.output
    assert isinstance(output, dict) and output["history_compacted"]
    reread = store.read(output["result_id"], "output", 0, 8000)
    assert "old" * 1000 in json.dumps(reread)
    assert manager.metrics.history_compacted_results == 1
    assert "runtime state" in view[-1].content
    if api_format == "anthropic":
        _, wire = anthropic_message_adapter.encode_messages(view)
        assert wire[-2]["content"][0]["id"] == "new"
        assert wire[-1]["content"][0]["tool_use_id"] == "new"
        assert wire[-1]["content"][1]["type"] == "text"
    else:
        wire = [openai_message_adapter.encode_message(message) for message in view]
        assert wire[-2]["tool_call_id"] == "new" and wire[-1]["role"] == "user"


def test_unseen_and_latest_failure_are_protected(tmp_path):
    manager = ContextManager(
        ResultStore(
            tmp_path,
            ContextConfig(
                max_input_tokens=6500, history_trigger_tokens=1625, recent_tool_batches=1
            ),
        ),
        api_format="openai",
        max_output_tokens=1024,
    )
    raw = [Message(role="user", content="goal")]
    for identifier, name, ok in (
        ("failed", "search_text", False),
        ("unseen", "read_file", True),
        ("recent", "read_file", True),
    ):
        call, result, messages = batch(identifier, "x" * 3000, name=name, ok=ok)
        manager.observe(call, result)
        raw.extend(messages)
        if identifier == "failed":
            manager.prepare(raw, [])
            manager.observe_usage(None)
    assert manager.prepare(raw, []) == raw
    assert manager.metrics.history_compacted_results == 0


def test_fix_state_downgrades_test_and_submission_on_edit():
    state = TaskContextState("fix", {"workspace_version": "v3"})
    state.observe(
        ToolCall(id="test", name="run_tests"),
        ToolResult(
            ok=True,
            output={
                "entry": "pytest",
                "ok": True,
                "exit_code": 0,
                "workspace_version": "v3",
            },
        ),
    )
    state.observe(
        ToolCall(id="submit", name="submit_fix"),
        ToolResult(
            ok=True,
            output={
                "accepted": True,
                "workspace_version": "v3",
            },
        ),
    )
    assert state.snapshot()["current_version_test_status"] == "passed"
    assert state.snapshot()["current_version_submission_verified"]
    state.observe(
        ToolCall(id="edit", name="edit_file"),
        ToolResult(
            ok=True,
            output={
                "path": "a.py",
                "workspace_version": "v4",
            },
        ),
    )
    current = state.snapshot()
    assert current["current_version_test_status"] == "unverified"
    assert current["last_test"]["current_version"] is False
    assert current["current_version_submission_verified"] is False
    assert current["recent_edited_files"] == ["a.py"]


def test_failed_test_invalidates_same_version_submission():
    state = TaskContextState("fix", {"workspace_version": "v1"})
    state.observe(
        ToolCall(id="submit", name="submit_fix"),
        ToolResult(
            ok=True,
            output={
                "accepted": True,
                "workspace_version": "v1",
            },
        ),
    )
    state.observe(
        ToolCall(id="test", name="run_tests"),
        ToolResult(
            ok=False,
            output={
                "entry": "pytest",
                "ok": False,
                "exit_code": 1,
                "workspace_version": "v1",
                "error_type": "test_failed",
                "output": "test log\nFAILED tests/test_demo.py::test_value",
            },
        ),
    )
    current = state.snapshot()
    assert current["last_submission"]["accepted"]
    assert not current["current_version_submission_verified"]
    assert current["current_version_test_status"] == "failed"
    assert current["last_test"]["failure_excerpt"] == "FAILED tests/test_demo.py::test_value"


def test_review_state_reports_retrieval_and_evidence_separately():
    state = TaskContextState("review", {"base_version": "base", "head_version": "head"})
    state.observe(
        ToolCall(id="diff", name="get_review_diff", arguments='{"offset": 15}'),
        ToolResult(ok=True, output={"path": "a.py", "diff": "+hello"}),
    )
    state.observe(
        ToolCall(id="read", name="read_review_file"),
        ToolResult(
            ok=True,
            output={
                "id": "ev-1",
                "side": "head",
                "path": "a.py",
                "start_line": 5,
                "end_line": 6,
                "snapshot_version": "head",
            },
        ),
    )
    current = state.snapshot()
    assert current["recent_retrieved_diff_pages"] == [{"path": "a.py", "start": 15, "end": 21}]
    assert current["recent_issued_evidence"][0]["evidence_id"] == "ev-1"
    assert current["last_submission"] is None


@pytest.mark.parametrize("trigger", [32000, 48000, 64000])
def test_absolute_threshold_compacts_one_request_and_preserves_recent_batches(tmp_path, trigger):
    """三档阈值在相同硬预算下实际触发，保护最近四批并保持原始正文可用。"""
    manager = ContextManager(
        ResultStore(tmp_path, ContextConfig(history_trigger_tokens=trigger)),
        api_format="openai",
        max_output_tokens=8192,
    )
    raw = [Message(role="user", content="review the repository")]
    for number in range(64):
        call, result, messages = batch(str(number), "x" * 5000)
        manager.observe(call, result)
        raw.extend(messages)
        view = manager.prepare(raw, [])
        if manager.metrics.history_compacted_results:
            assert manager.metrics.last_before_history_estimated_input_tokens >= trigger
            assert manager.metrics.last_new_history_saved_wire_bytes > 0
            assert view[-8:] == raw[-8:]
            assert all(
                message.content.output == "x" * 5000 for message in raw if message.role == "tool"
            )
            assert manager.limit == 160000
            break
        manager.observe_usage(None)
    else:
        pytest.fail("history did not compact at the configured threshold")


def test_repeated_requests_do_not_add_together_for_threshold(tmp_path):
    """多次请求的累计usage超过触发线，单次上下文仍小则不触发历史整理。"""
    manager = ContextManager(
        ResultStore(tmp_path, ContextConfig(history_trigger_tokens=32000)),
        api_format="openai",
        max_output_tokens=8192,
    )
    raw = [Message(role="user", content="goal")]
    for number in range(6):
        call, result, messages = batch(str(number), "x" * 4000)
        manager.observe(call, result)
        raw.extend(messages)
    for _ in range(20):
        assert manager.prepare(raw, []) == raw
        manager.observe_usage(10000)
    assert manager.metrics.last_before_history_estimated_input_tokens < 32000
    assert manager.metrics.history_compacted_results == 0


def test_trigger_must_fit_effective_model_input_budget():
    """声明的模型窗口扣除输出后不足以容纳触发线时，装配前报告配置错误。"""
    with pytest.raises(ValueError, match="history_trigger_tokens"):
        ContextConfig(history_trigger_tokens=64000, max_input_tokens=64000).input_limit(8192)
