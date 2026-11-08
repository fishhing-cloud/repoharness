"""离线验证原文保存、发送预览、请求预算与公开工件回读。"""

import io
import json
from pathlib import Path

import pytest

from repoharness.context.manager import ContextBudgetExceeded, ContextManager
from repoharness.context.results import ResultStore, json_text
from repoharness.context.schemas import ContextConfig
from repoharness.contracts import (
    Message,
    ModelResponse,
    ToolCall,
    ToolDefinition,
    ToolResult,
)
from repoharness.execution.output import OUTPUT_BYTES, OutputCapture
from repoharness.models.model_client import ModelClient
from repoharness.runtime.loop import AgentRuntime
from repoharness.tools.base import ToolError
from repoharness.tools.read_tool_result import ReadToolResultTool
from repoharness.tools.registry import ToolRegistry
from tests.fakes import ScriptedModel


def manager(tmp_path, api_format="openai", **overrides):
    """在临时目录构造真实上下文组件，不创建模型连接。"""
    if "history_trigger_tokens" not in overrides:
        limit = overrides.get("max_input_tokens", 160000)
        window = overrides.get("model_context_tokens")
        if window is not None:
            limit = min(limit, window - 8192 - 4096)
        overrides["history_trigger_tokens"] = min(48000, max(512, limit // 2))
    config = ContextConfig(**overrides)
    store = ResultStore(tmp_path, config)
    return ContextManager(store, api_format=api_format, max_output_tokens=8192)


def call(name="read_file", **arguments):
    """生成一个固定 ID 的合法调用，便于核对引用及工具配对。"""
    return ToolCall(id="observed-1", name=name, arguments=json.dumps(arguments))


@pytest.mark.parametrize("api_format", ["openai", "anthropic"])
def test_preview_is_only_model_view_and_pairing_is_unchanged(tmp_path, api_format):
    """原文、assistant 和 ToolResult 状态不变，发送副本包含可回读引用。"""
    ctx = manager(tmp_path, api_format)
    action = call(file_path="module.py", line_numbers=True)
    raw = "".join(f"{n}: value_{n} = {n}\n" for n in range(1, 2000))
    original = ToolResult(ok=True, output=raw)
    assistant = Message(role="assistant", tool_calls=[action])
    history = [
        Message(role="system", content="constraints"),
        assistant,
        Message(role="tool", tool_call_id=action.id, content=original),
    ]
    ctx.observe(action, original)
    view = ctx.prepare(history, [])
    assert view[1] == assistant
    assert view[2].tool_call_id == action.id
    assert view[2].content.ok is True
    assert view[2].content.output["omitted"] is True
    assert len(json_text(view[2].content.model_dump(mode="json"))) <= ctx.config.tool_result_chars
    assert history[2].content.output == raw
    page = ctx.store.read("tool-result-001", "output", 0, len(raw))
    assert page["content"] == raw and page["next_offset"] is None
    assert ctx.prepare(history, []) == view
    assert ctx.metrics.persisted_results == 1


def test_small_outputs_do_not_create_artifacts(tmp_path):
    """正常短结果原样发送，无需为每次调用增加中间文件。"""
    ctx = manager(tmp_path)
    action = call()
    result = ToolResult(ok=True, output={"entries": []})
    ctx.observe(action, result)
    assert ctx.metrics.persisted_results == 0
    assert not (tmp_path / "tool-results").exists()


def test_failure_preview_preserves_status_and_error_region(tmp_path):
    """丢弃安装噪声的同时保留原始失败状态、版本和错误片段。"""
    ctx = manager(tmp_path)
    text = (
        "installing dependency\n" * 1000
        + "\n_______ test_bad _______\nE assert 1 == 2\n"
    )
    text += (
        "noise\n" * 1000
        + "FAILED tests/test_x.py::test_bad - AssertionError\n1 failed\n"
    )
    result = ToolResult(
        ok=False,
        error_type="tests_failed",
        output={
            "entry": "visible",
            "exit_code": 1,
            "workspace_version": "version-1",
            "selection": {"targets": ["tests/test_x.py"], "collect_only": False},
            "output": text,
        },
    )
    ctx.observe(call("run_tests"), result)
    preview = ctx.previews["observed-1"]
    assert not preview.ok and preview.error_type == "tests_failed"
    assert preview.output["test_result"]["exit_code"] == 1
    assert preview.output["test_result"]["workspace_version"] == "version-1"
    excerpts = preview.output["excerpts"]
    assert any("assert 1 == 2" in x["text"] for x in excerpts)
    assert any("1 failed" in x["text"] for x in excerpts)
    assert all(text[x["start_char"] : x["end_char"]] == x["text"] for x in excerpts)
    assert len(json_text(preview.model_dump(mode="json"))) <= ctx.config.test_result_chars
    assert result.output["output"] == text


@pytest.mark.parametrize("name", ["search_text", "read_review_file", "get_review_diff"])
def test_structured_previews_keep_coverage_and_evidence_metadata(tmp_path, name):
    """搜索完整性、固定版本和正式证据 ID 不因预览而丢失或被重新签发。"""
    ctx = manager(tmp_path)
    if name == "search_text":
        output = {
            "matches": [
                {"path": f"x/{n}.py", "line": n, "text": "a" * 500} for n in range(100)
            ],
            "limit_reached": True,
            "limit_reason": "max_files",
            "next_offset": None,
            "scanned_files": 300,
        }
    elif name == "read_review_file":
        output = {
            "id": "ev-original",
            "side": "head",
            "path": "module.py",
            "start_line": 10,
            "end_line": 200,
            "file_sha256": "file-version",
            "snapshot_version": "fixed-head",
            "quote": "original code\n" * 1200,
        }
    else:
        output = {
            "base_version": "fixed-base",
            "head_version": "fixed-head",
            "path": "x.py",
            "diff": "--- a/x.py\n+++ b/x.py\n" + "@@ -1,2 +1,3 @@\n+a\n" * 1000,
            "next_offset": 30000,
        }
    ctx.observe(call(name), ToolResult(ok=True, output=output))
    p = ctx.previews["observed-1"].output
    if name == "search_text":
        assert p["metadata"]["limit_reason"] == "max_files"
        assert p["metadata"]["scanned_files"] == 300
        assert p["shown_matches"] < p["returned_matches"]
    elif name == "read_review_file":
        assert p["evidence"]["id"] == "ev-original"
        assert p["evidence"]["snapshot_version"] == "fixed-head"
        assert not p["quote_complete"] and p["shown_end_line"] < 1200 + 10
    else:
        assert p["metadata"]["head_version"] == "fixed-head"
        assert not p["partial_hunk"]
    saved = json.loads((tmp_path / "tool-results/tool-result-001.json").read_text())
    assert saved["result"]["output"] == output


def test_reader_paginates_unicode_and_returns_structured_objects(tmp_path):
    """字符偏移与字节偏移分开，完整小对象仍以对象返回而非嵌套 JSON 字符串。"""
    ctx = manager(tmp_path)
    original = "中文🙂\n" * 6000
    ctx.observe(call(), ToolResult(ok=True, output=original))
    tool = ReadToolResultTool(ctx.store)
    offset = 0
    parts = []
    while True:
        page = tool.invoke(
            {"result_id": "tool-result-001", "offset": offset, "max_chars": 7999}
        )
        parts.append(page["content"])
        if page["next_offset"] is None:
            break
        offset = page["next_offset"]
    assert "".join(parts) == original
    obj = {"entries": [], "message": "中文"}
    other = ToolCall(id="second", name="search_text", arguments="{}")
    result_id = ctx.store.persist(other, ToolResult(ok=True, output=obj))
    assert ctx.store.read(result_id, "output", 0, 8000)["content"] == obj


@pytest.mark.parametrize(
    "arguments",
    [
        {"result_id": "../../evaluation/hidden.json"},
        {"result_id": "tool-result-001", "path": "secret"},
        {"result_id": "tool-result-001", "offset": -1},
        {"result_id": "tool-result-001", "section": "hidden_tests"},
    ],
)
def test_reader_rejects_arbitrary_paths_and_invalid_parameters(tmp_path, arguments):
    """公开工件工具的 Schema 不提供访问评测资料的路径入口。"""
    tool = ReadToolResultTool(manager(tmp_path).store)
    result = ToolRegistry([tool]).execute(
        ToolCall(id="read", name="read_tool_result", arguments=json.dumps(arguments))
    )
    assert not result.ok and result.error_type == "invalid_arguments"


def test_unknown_offset_tampering_and_storage_limits_fail_explicitly(tmp_path):
    """未知 ID、超范围、原文被改和保存失败都不能伪装成成功回读。"""
    ctx = manager(tmp_path)
    with pytest.raises(ToolError, match="未在本次运行登记"):
        ctx.store.read("tool-result-999", "output", 0, 100)
    ctx.observe(call(), ToolResult(ok=True, output="x" * 15000))
    with pytest.raises(ToolError, match="offset"):
        ctx.store.read("tool-result-001", "output", 99999, 100)
    artifact = tmp_path / "tool-results/tool-result-001.json"
    artifact.write_text("replaced")
    with pytest.raises(ToolError, match="已变化"):
        ctx.store.read("tool-result-001", "output", 0, 100)
    other = tmp_path / "other"
    other.mkdir()
    small = manager(other, max_result_bytes=4096, max_store_bytes=4096)
    with pytest.raises(ToolError, match="存储上限"):
        small.observe(call(), ToolResult(ok=True, output="x" * 15000))
    assert small.metrics.previewed_results == 0


def test_budget_counts_schemas_thinking_and_does_not_delete_assistant(tmp_path):
    """Schema和签名思考块也占预算；不通过清空 assistant 来强行满足上限。"""
    ctx = manager(tmp_path, "anthropic", max_input_tokens=1024)
    assistant = Message(
        role="assistant",
        provider_metadata={
            "anthropic": {
                "content": [
                    {
                        "type": "thinking",
                        "thinking": "reason " * 3000,
                        "signature": "signed",
                    },
                    {"type": "text", "text": "working"},
                ]
            }
        },
    )
    with pytest.raises(ContextBudgetExceeded):
        ctx.prepare([Message(role="system", content="fixed"), assistant], [])
    assert (
        assistant.provider_metadata["anthropic"]["content"][0]["signature"] == "signed"
    )
    ctx = manager(tmp_path, max_input_tokens=1024)
    tool = ToolDefinition(name="huge", description="schema " * 4000, parameters={})
    with pytest.raises(ContextBudgetExceeded):
        ctx.prepare([Message(role="user", content="hi")], [tool])


def test_budget_stop_does_not_count_an_unsent_api_attempt(tmp_path):
    """预算拒绝保留完整任务输入，真实 API 尝试数、轮数和 usage 都不增加。"""
    ctx = manager(tmp_path, max_input_tokens=1024)
    model = ScriptedModel([])
    result = AgentRuntime(model, ToolRegistry(), system_prompt="s", context=ctx).run(
        "x" * 10000
    )
    assert result.status == "context_limit"
    assert result.rounds == 0 and not result.usages and not result.model_attempts
    assert result.messages[-1].content == "x" * 10000
    assert result.context_metrics.budget_exceeded == 1
    assert not model.requests


def test_usage_calibration_only_moves_up_and_window_reserves_output(tmp_path):
    """预算估算向上校准，模型窗口显式预留输出和安全余量。"""
    ctx = manager(tmp_path, model_context_tokens=20000)
    assert ctx.limit == 20000 - 8192 - 4096
    ctx.prepare([Message(role="user", content="hi")], [])
    ctx.observe_usage(ctx.last_estimate * 2)
    factor = ctx.metrics.calibration_factor
    assert factor > 2
    ctx.observe_usage(None)
    ctx.observe_usage(1)
    assert ctx.metrics.calibration_factor == factor
    with pytest.raises(ValueError, match="窗口不足"):
        ContextConfig(model_context_tokens=4096).input_limit(8192)


def test_streamed_log_preserves_middle_and_can_be_reread(tmp_path):
    """内存头尾省略的中间字节仍保存在日志中，回读不依赖重复执行测试。"""
    raw = b"start\n" + b"x" * 70000 + b"IMPORTANT_MIDDLE\n" + b"y" * 70000 + b"end\n"
    log = tmp_path / "tested-001.log"
    capture = OutputCapture(log)
    capture.consume(io.BytesIO(raw))
    assert capture.error is None and capture.saved == len(raw)
    assert log.read_bytes() == raw
    assert len(capture.preview().encode()) == OUTPUT_BYTES
    assert "IMPORTANT_MIDDLE" not in capture.preview()
    ctx = manager(tmp_path)
    ctx.observe(
        call("run_tests"),
        ToolResult(
            ok=True,
            output={
                "output": capture.preview(),
                "exit_code": 0,
                "workspace_version": "v1",
                "output_log": str(log),
                "output_log_truncated": False,
            },
        ),
    )
    page = ctx.store.read("tool-result-001", "test_log", 70000, 200)
    assert "IMPORTANT_MIDDLE" in page["content"] and not page["source_truncated"]


def test_stream_log_file_and_run_quotas_are_explicit(tmp_path, monkeypatch):
    """达到磁盘上限仍排空输出，完整性标志能够区分捕获总量和保存量。"""
    monkeypatch.setattr("repoharness.execution.output.MAX_LOG_BYTES", 100)
    monkeypatch.setattr("repoharness.execution.output.MAX_RUN_LOG_BYTES", 150)
    first = OutputCapture(tmp_path / "tested-001.log")
    first.consume(io.BytesIO(b"a" * 200))
    second = OutputCapture(tmp_path / "tested-002.log")
    second.consume(io.BytesIO(b"b" * 200))
    assert first.total == second.total == 200
    assert first.saved == 100 and second.saved == 50


def test_log_write_failure_is_recorded_without_blocking_output(tmp_path):
    """已存在的日志不被覆盖；写入失败后仍消费管道，避免进程死锁。"""
    log = tmp_path / "tested-001.log"
    log.write_bytes(b"original")
    capture = OutputCapture(log)
    capture.consume(io.BytesIO(b"new output" * 10000))
    assert capture.error is not None and capture.total == 100000
    assert log.read_bytes() == b"original"
    assert not capture.log_created


def test_preview_reread_offsets_address_the_exact_diff_or_quote(tmp_path):
    """预览的代码字符偏移用于原文字段，不能误用为整个JSON对象的偏移。"""
    ctx = manager(tmp_path)
    diff = "--- a/x.py\n+++ b/x.py\n" + "@@ -1 +1 @@\n-old\n+new\n" * 1000
    action = call("get_review_diff")
    ctx.observe(action, ToolResult(ok=True, output={"diff": diff, "next_offset": None}))
    preview = ctx.previews[action.id].output
    args = preview["read_more"]["arguments"]
    page = ReadToolResultTool(ctx.store).invoke(args)
    assert args["section"] == "diff"
    assert preview["diff_preview"] + page["content"] == diff[: page["next_offset"]]


def test_new_conversation_can_reuse_call_id_without_reusing_old_preview(tmp_path):
    """清空会话后同名调用取得新结果ID，旧的原文仍独立保存。"""
    ctx = manager(tmp_path)
    first, second = object(), object()
    ctx.begin_conversation(first)
    ctx.observe(call(), ToolResult(ok=True, output="old\n" * 5000))
    ctx.begin_conversation(first)
    assert "observed-1" in ctx.previews
    ctx.begin_conversation(second)
    assert not ctx.previews
    ctx.observe(call(), ToolResult(ok=True, output="new\n" * 5000))
    assert ctx.previews["observed-1"].output["result_id"] == "tool-result-002"
    assert ctx.store.read("tool-result-001", "output", 0, 4)["content"] == "old\n"
    assert ctx.store.read("tool-result-002", "output", 0, 4)["content"] == "new\n"


def test_result_directory_links_and_foreign_test_logs_are_rejected(
    tmp_path, monkeypatch
):
    """无需Windows链接权限也检查链接防线，外部测试日志不能被登记进公开索引。"""
    ctx = manager(tmp_path)
    old = Path.is_symlink
    monkeypatch.setattr(
        Path, "is_symlink", lambda p: p == ctx.store.directory or old(p)
    )
    with pytest.raises(ToolError, match="符号链接"):
        ctx.observe(call(), ToolResult(ok=True, output="x" * 20000))
    monkeypatch.setattr(Path, "is_symlink", old)
    outside = tmp_path / "evaluation"
    outside.mkdir()
    log = outside / "tested-001.log"
    log.write_text("hidden-canary")
    with pytest.raises(ToolError, match="越界"):
        ctx.observe(
            call("run_tests"), ToolResult(ok=True, output={"output_log": str(log)})
        )
    assert not ctx.store.entries


def test_archive_failure_stops_after_effect_and_keeps_original_observation(tmp_path):
    """保存失败不重放已经执行的工具，真实成功结果与配对仍留在最终历史。"""
    ctx = manager(tmp_path, max_result_bytes=4096, max_store_bytes=4096)

    class LargeTool:
        """记录调用次数以确认故障没有导致副作用重放。"""

        definition = ToolDefinition(name="large", description="large", parameters={})
        count = 0

        def invoke(self, arguments):
            """返回超过工件限额的大结果。"""
            self.count += 1
            return "x" * 20000

    tool = LargeTool()
    model = ScriptedModel(
        [ModelResponse(tool_calls=[call("large")], finish_reason="tool_calls")]
    )
    result = AgentRuntime(
        model, ToolRegistry([tool]), system_prompt="s", context=ctx
    ).run("work")
    assert result.status == "artifact_error" and tool.count == 1
    assert result.rounds == 1 and result.tool_success_count == 1
    assert result.messages[-1].content.output == "x" * 20000
    assert result.messages[-1].tool_call_id == "observed-1"


def test_completion_validator_receives_full_result_not_preview(tmp_path):
    """模型发送视图不能改变任务完成验证和审计所看到的原始观察。"""
    ctx = manager(tmp_path)

    class LargeTool:
        """生成可辨认的长原文。"""

        definition = ToolDefinition(name="large", description="large", parameters={})

        def invoke(self, arguments):
            """模拟长工具结果。"""
            return "full-evidence\n" * 2000

    class Validator:
        """检查Loop把原始Conversation交给完成验证器。"""

        def validate_completion(self, messages):
            """原始观察必须保持完整字符串。"""
            tool = next(m for m in messages if m.role == "tool")
            assert tool.content.output == "full-evidence\n" * 2000
            return None

    model = ScriptedModel(
        [
            ModelResponse(tool_calls=[call("large")], finish_reason="tool_calls"),
            ModelResponse(content="done"),
        ]
    )
    result = AgentRuntime(
        model,
        ToolRegistry([LargeTool()]),
        system_prompt="s",
        context=ctx,
        completion_validator=Validator(),
    ).run("work")
    assert result.status == "completed"
    assert isinstance(model.requests[1][0][-1].content.output, dict)


@pytest.mark.parametrize("api_format", ["openai", "anthropic"])
def test_real_sdk_request_receives_preview_and_raw_result_stays_in_run(
    tmp_path, sdk_call, api_format
):
    """两种官方 SDK 请求都使用预览，回放原始历史时仍能取得原文。"""
    action = call("large")
    if api_format == "openai":
        responses = [
            {
                "choices": [
                    {
                        "message": {
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": action.id,
                                    "type": "function",
                                    "function": {"name": "large", "arguments": "{}"},
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
                "usage": {"prompt_tokens": 100, "completion_tokens": 10},
            },
            {
                "choices": [{"message": {"content": "done"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 2000, "completion_tokens": 10},
            },
        ]
    else:
        responses = [
            {
                "content": [
                    {
                        "type": "thinking",
                        "thinking": "inspect",
                        "signature": "original",
                    },
                    {"type": "tool_use", "id": action.id, "name": "large", "input": {}},
                ],
                "stop_reason": "tool_use",
                "usage": {"input_tokens": 100, "output_tokens": 10},
            },
            {
                "content": [{"type": "text", "text": "done"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 2000, "output_tokens": 10},
            },
        ]
    requests = sdk_call(api_format, responses)

    class LargeTool:
        """只返回固定长文本，不执行外部操作。"""

        definition = ToolDefinition(
            name="large", description="large", parameters={"type": "object"}
        )

        def invoke(self, arguments):
            """返回足以触发阈值的原始文本。"""
            return "original\n" * 4000

    model = ModelClient(
        api_format=api_format,
        api_key="offline",
        model="fake",
        base_url="https://example.invalid",
    )
    result = AgentRuntime(
        model,
        ToolRegistry([LargeTool()]),
        system_prompt="system",
        context=manager(tmp_path, api_format),
    ).run("inspect")
    assert result.status == "completed" and result.tool_success_count == 1
    assert result.messages[-2].content.output == "original\n" * 4000
    encoded = json.dumps(requests[1]["messages"], ensure_ascii=False)
    assert "tool-result-001" in encoded and len(encoded) < 15000
    if api_format == "anthropic":
        assert requests[1]["messages"][1]["content"][0]["signature"] == "original"


def test_large_single_diff_hunk_shows_code_and_marks_partial(tmp_path):
    """单个hunk超限时展示代码并标明不完整，而非只返回diff文件头。"""
    ctx = manager(tmp_path)
    text = "--- a/x.py\n+++ b/x.py\n@@ -1,1000 +1,1000 @@\n" + "+code_line\n" * 2000
    ctx.observe(call("get_review_diff"), ToolResult(ok=True, output={"diff": text}))
    preview = ctx.previews["observed-1"].output
    assert "+code_line" in preview["diff_preview"] and preview["partial_hunk"]
    assert preview["last_line_complete"]
