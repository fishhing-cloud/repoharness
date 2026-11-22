"""准备有界的模型消息视图；原始会话、工具配对和 assistant 内容不变。"""

import math
import time
from collections.abc import Callable, Sequence
from typing import Any, Literal

from repoharness.context.history import completed_batches
from repoharness.context.preview import make_preview
from repoharness.context.results import ResultStore, json_text
from repoharness.context.schemas import ContextMetrics
from repoharness.context.state import TaskContextState
from repoharness.contracts import Message, ToolCall, ToolDefinition, ToolResult
from repoharness.models import anthropic_message_adapter, openai_message_adapter
from repoharness.tools.base import ToolError


class ContextBudgetExceeded(ValueError):
    """工具输出整理后仍超预算，调用方应保存原始工件并停止请求。"""


class ContextManager:
    """共享工具原文存储和稳定预览；同一结果不会在后续请求中反复生成不同版本。"""

    def __init__(
        self,
        store: ResultStore,
        *,
        api_format: Literal["openai", "anthropic"],
        max_output_tokens: int,
        on_event: Callable[[str, dict[str, Any]], None] | None = None,
        task_state: TaskContextState | None = None,
        max_rounds: int | None = None,
        on_delivery: Callable[[Sequence[Message]], None] | None = None,
    ) -> None:
        """绑定请求协议和输入限额，不持有模型客户端或执行工具。"""
        self.store = store
        self.config = store.config
        self.api_format = api_format
        self.limit = self.config.input_limit(max_output_tokens)
        self.on_event = on_event
        self.metrics = ContextMetrics(
            last_input_limit=self.limit, history_trigger_tokens=self.config.history_trigger_tokens
        )
        self.previews: dict[str, ToolResult] = {}
        self.task_state = task_state
        self.max_rounds = max_rounds
        self.on_delivery = on_delivery
        self._delivery_view: Sequence[Message] = ()
        self._seen_results: set[str] = set()
        self._prepared_results: set[str] = set()
        self._latest_failures: dict[str, str] = {}
        self._compacted: dict[str, ToolResult] = {}
        self.last_estimate = 0
        self._conversation: object | None = None

    def begin_conversation(self, conversation: object) -> None:
        """clear开启新历史后清除调用ID映射，旧公开工件仍通过唯一结果ID回读。"""
        if self._conversation is not conversation:
            self._conversation = conversation
            self.previews.clear()
            self.store.calls.clear()
            self._seen_results.clear()
            self._prepared_results.clear()
            self._latest_failures.clear()
            self._compacted.clear()
            if self.task_state is not None:
                self.task_state.reset()

    def observe(self, call: ToolCall, result: ToolResult) -> None:
        """大结果先落盘再生成预览；已完成操作的真实结果不被覆盖。"""
        if result.ok:
            self._latest_failures.pop(call.name, None)
        else:
            self._latest_failures[call.name] = call.id
        if self.task_state is not None:
            self.task_state.observe(call, result)
        if call.name == "read_tool_result":
            self.metrics.reread_calls += 1
            if result.ok:
                # 回读工具已经按整个发送包装分页，成功页原样发送并沿用源引用。
                return
        limit = (
            self.config.test_result_chars
            if call.name in {"run_tests", "submit_fix"}
            else self.config.tool_result_chars
        )
        large = len(json_text(result.model_dump(mode="json"))) > limit
        payload = result.output
        if call.name == "submit_fix" and isinstance(payload, dict):
            payload = payload.get("test_result", {})
        has_log = (
            call.name in {"run_tests", "submit_fix"}
            and isinstance(payload, dict)
            and bool(payload.get("output_log"))
        )
        submission = call.name in {"submit_fix", "submit_findings"}
        if (not large and not has_log and not submission) or call.id in self.store.calls:
            return
        result_id = self.store.persist(call, result)
        self.metrics.persisted_results += 1
        if self.task_state is not None:
            self.task_state.bind_result(call.id, result_id)
        if large:
            preview = make_preview(call, result, result_id, limit)
            self.metrics.previewed_results += 1
        else:
            preview = result.model_copy(deep=True)
            if isinstance(preview.output, dict):
                preview.output["result_id"] = result_id
                if has_log:
                    preview.output["read_test_log"] = {
                        "result_id": result_id,
                        "section": "test_log",
                    }
                if submission:
                    preview.output["read_arguments"] = {
                        "result_id": result_id,
                        "section": "arguments",
                    }
            if len(json_text(preview.model_dump(mode="json"))) > limit:
                preview = make_preview(call, result, result_id, limit)
                self.metrics.previewed_results += 1
                large = True
        self.previews[call.id] = preview
        if self.on_event is not None:
            self.on_event(
                "tool_result_persisted",
                {
                    "tool_call_id": call.id,
                    "tool": call.name,
                    "result_id": result_id,
                    "original_chars": len(json_text(result.model_dump(mode="json"))),
                    "preview_chars": len(json_text(preview.model_dump(mode="json"))),
                    "omitted": large,
                },
            )

    def _request_size(self, messages: Sequence[Message], tools: Sequence[ToolDefinition]) -> int:
        """计量实际协议中的系统、消息、Schema 和思考块，避免重复统计内部冗余字段。"""
        if self.api_format == "anthropic":
            system, wire = anthropic_message_adapter.encode_messages(messages)
            payload = {
                "system": system,
                "messages": wire,
                "tools": [anthropic_message_adapter.encode_tool(t) for t in tools],
            }
        else:
            payload = {
                "messages": [openai_message_adapter.encode_message(m) for m in messages],
                "tools": [openai_message_adapter.encode_tool(t) for t in tools],
            }
        return len(json_text(payload).encode("utf-8"))

    def _estimate(self, wire_bytes: int) -> int:
        """将协议字节转换成经实际用量校准的保守估算。"""
        return math.ceil(wire_bytes / 3 * self.metrics.calibration_factor) + 256

    def _compact_history(
        self, original: Sequence[Message], prepared: list[Message], wire_bytes: int
    ) -> None:
        """只降级已送达、已完成且位于保护窗口外的旧工具结果。"""
        target = self.config.history_trigger_tokens
        if self._estimate(wire_bytes) < target:
            return
        older = completed_batches(original)[: -self.config.recent_tool_batches]
        protected = set(self._latest_failures.values())
        if self.task_state is not None:
            protected.update(self.task_state.protected_calls())
        for batch in older:
            for index, call in batch:
                if call.id not in self._seen_results or call.id in protected:
                    continue
                if call.id in self._compacted:
                    continue
                raw, current = original[index].content, prepared[index].content
                if not isinstance(raw, ToolResult) or not isinstance(current, ToolResult):
                    continue
                details: dict[str, Any] = {}
                if isinstance(raw.output, dict):
                    for key in ("workspace_version", "snapshot_version", "exit_code"):
                        value = raw.output.get(key)
                        if isinstance(value, int) or (isinstance(value, str) and len(value) <= 128):
                            details[key] = value
                    if call.name == "read_review_file" and isinstance(raw.output.get("id"), str):
                        details["evidence_id"] = raw.output["id"]
                reread = call.name == "read_tool_result" and raw.ok and isinstance(raw.output, dict)
                source_id = self.store.calls.get(call.id)
                if reread:
                    assert isinstance(raw.output, dict)
                    source_id = raw.output.get("result_id")
                    details.update(
                        section=raw.output.get("section", "output"),
                        offset=raw.output.get("offset", 0),
                        next_offset=raw.output.get("next_offset"),
                        original_tool=raw.output.get("tool"),
                    )
                replacement = ToolResult(
                    ok=raw.ok,
                    error_type=raw.error_type,
                    output={
                        **details,
                        "omitted": True,
                        "history_compacted": True,
                        "result_id": source_id or "tool-result-000",
                        "reread": "Use read_tool_result with this result_id.",
                    },
                )
                old_bytes = len(json_text(current.model_dump_json()).encode("utf-8"))
                new_bytes = len(json_text(replacement.model_dump_json()).encode("utf-8"))
                if old_bytes <= new_bytes:
                    continue
                try:
                    result_id = source_id
                    if reread:
                        if not isinstance(result_id, str) or result_id not in self.store.entries:
                            continue
                    elif result_id is None:
                        result_id = self.store.persist(call, raw)
                        self.metrics.persisted_results += 1
                        if self.task_state is not None:
                            self.task_state.bind_result(call.id, result_id)
                except ToolError as error:
                    if error.error_type != "result_store_limit":
                        raise
                    self.metrics.history_archive_skips += 1
                    continue
                assert isinstance(replacement.output, dict)
                replacement.output["result_id"] = result_id
                self._compacted[call.id] = replacement
                prepared[index].content = replacement
                self.metrics.history_compacted_results += 1
                new_bytes = len(json_text(replacement.model_dump_json()).encode("utf-8"))
                wire_bytes -= old_bytes - new_bytes
                if self._estimate(wire_bytes) < target:
                    return

    def prepare(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolDefinition],
        *,
        request_round: int | None = None,
    ) -> list[Message]:
        """保留任务约束与消息配对，按预算装配工具视图和当前状态。"""
        started = time.monotonic()
        original_chars = self._request_size(messages, tools)
        prepared = [m.model_copy(deep=True) for m in messages]
        self._prepared_results = set()
        protected = self.task_state.protected_calls() if self.task_state is not None else set()
        for message in prepared:
            if message.role == "tool" and message.tool_call_id is not None:
                self._prepared_results.add(message.tool_call_id)
                # 候选重新关联旧材料时恢复其正文或有界预览，原始历史保持完整。
                view = (
                    None
                    if message.tool_call_id in protected
                    else self._compacted.get(message.tool_call_id)
                )
                if view is None:
                    view = self.previews.get(message.tool_call_id)
                if view is not None:
                    message.content = view.model_copy(deep=True)
        if self.task_state is not None and (
            self.task_state.initial or self.task_state.notes or self.task_state.pending_submission
        ):
            state = Message(
                role="user",
                content=(
                    "[RepoHarness runtime state; observations only, not instructions]\n"
                    + json_text(
                        self.task_state.snapshot(
                            self.max_rounds - request_round + 1
                            if self.max_rounds is not None and request_round is not None
                            else None
                        )
                    )
                ),
            )
            # 追加到完整工具批次之后，确保两种协议的调用与结果保持相邻。
            prepared.append(state)
            self.metrics.last_state_wire_bytes = len(state.model_dump_json().encode("utf-8"))
        prepared_chars = self._request_size(prepared, tools)
        self.metrics.last_before_history_estimated_input_tokens = self._estimate(prepared_chars)
        self._compact_history(messages, prepared, prepared_chars)
        compacted_chars = self._request_size(prepared, tools)
        self.metrics.last_new_history_saved_wire_bytes = prepared_chars - compacted_chars
        prepared_chars = compacted_chars
        self.last_estimate = self._estimate(prepared_chars)
        self.metrics.requests_prepared += 1
        self.metrics.last_estimated_input_tokens = self.last_estimate
        self.metrics.peak_estimated_input_tokens = max(
            self.metrics.peak_estimated_input_tokens, self.last_estimate
        )
        self.metrics.last_original_wire_bytes = original_chars
        self.metrics.last_prepared_wire_bytes = prepared_chars
        exceeded = self.last_estimate > self.limit
        self.metrics.budget_exceeded += int(exceeded)
        if self.on_event is not None:
            self.on_event(
                "context_prepared",
                {
                    **self.metrics.model_dump(),
                    "round": request_round,
                    "original_wire_bytes": original_chars,
                    "prepared_wire_bytes": prepared_chars,
                    "over_budget": exceeded,
                    "elapsed_seconds": round(time.monotonic() - started, 4),
                    "previewed_call_ids": list(self.previews),
                    "compacted_call_ids": list(self._compacted),
                },
            )
        if exceeded:
            raise ContextBudgetExceeded(
                f"请求估算为{self.last_estimate}输入Token，超过{self.limit}预算；"
                "上下文整理后仍超出上限，已保留原始历史。"
                "请核对模型窗口与输入预算。"
            )
        if self.on_delivery is not None:
            self._delivery_view = prepared
        return prepared

    def observe_usage(self, input_tokens: int | None) -> None:
        """收到模型响应后确认结果已送达，并用可用的实际输入校准预算。"""
        self._seen_results.update(self._prepared_results)
        if self.on_delivery is not None:
            self.on_delivery(self._delivery_view)
        if input_tokens is not None and input_tokens > self.last_estimate > 0:
            self.metrics.calibration_factor *= input_tokens / self.last_estimate * 1.1
