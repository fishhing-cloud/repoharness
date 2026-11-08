"""The learn-claude-code loop, rewritten against provider-neutral interfaces."""

import time
from collections.abc import Callable
from typing import Any

from repoharness.context.conversation import Conversation
from repoharness.context.manager import ContextBudgetExceeded, ContextManager
from repoharness.contracts import (
    Message,
    ModelAttempt,
    ModelResponse,
    RunResult,
    RunStatus,
    RuntimeConfig,
    TokenUsage,
    ToolCall,
    ToolResult,
)
from repoharness.models.model_client import ModelClient, ModelError
from repoharness.runtime.completion import CompletionValidator
from repoharness.tools.base import ToolError, ToolExecutor


class AgentRuntime:
    """驱动单 Agent 的模型与工具循环；故障恢复只重发模型请求，不重放工具副作用。"""

    def __init__(
        self,
        model: ModelClient,
        tools: ToolExecutor,
        *,
        system_prompt: str,
        config: RuntimeConfig | None = None,
        on_tool_result: Callable[[ToolCall, ToolResult], None] | None = None,
        completion_validator: CompletionValidator | None = None,
        on_run_finished: Callable[[RunResult], None] | None = None,
        on_checkpoint: Callable[[str, list[Message], int], None] | None = None,
        on_model_event: Callable[[str, dict[str, Any]], None] | None = None,
        context: ContextManager | None = None,
    ) -> None:
        self.model = model
        self.tools = tools
        self.system_prompt = system_prompt
        self.config = config or RuntimeConfig()
        self.on_tool_result = on_tool_result
        self.completion_validator = completion_validator
        self.on_run_finished = on_run_finished
        self.on_checkpoint = on_checkpoint
        self.on_model_event = on_model_event
        self.context = context

    def run(self, prompt: str, *, conversation: Conversation | None = None) -> RunResult:
        """在统一预算内处理用户任务，有限恢复请求故障，并通过回调持久化运行状态。"""
        if not prompt.strip():
            raise ValueError("prompt must not be empty.")
        if conversation is None:
            conversation = Conversation(self.system_prompt)
        if self.context is not None:
            self.context.begin_conversation(conversation)
        conversation.append_user(prompt)
        rounds = 0
        tool_count = 0
        # 执行预算仍按实际进入分发器的次数限制；指标包含拒绝和未执行的配对结果。
        tool_result_count = 0
        tool_success_count = 0
        completion_corrections = 0
        usages: list[TokenUsage] = []
        attempts: list[ModelAttempt] = []
        incomplete: list[ModelResponse] = []
        retry_number = 0
        recoveries = 0
        reliability = self.config.reliability
        started = time.monotonic()

        def remaining() -> float:
            """在请求、等待和工具边界检查总时限；阻塞操作仍受自己的超时控制。"""
            limit = reliability.max_elapsed_seconds
            return float("inf") if limit is None else limit - (time.monotonic() - started)

        seen_ids = {call.id for message in conversation.snapshot() for call in message.tool_calls}

        def finish(
            status: RunStatus,
            *,
            text: str = "",
            error: str | None = None,
        ) -> RunResult:
            result = RunResult(
                status=status,
                final_text=text,
                error=error,
                rounds=rounds,
                tool_counts=tool_result_count,
                tool_success_count=tool_success_count,
                messages=conversation.snapshot(),
                usages=usages,
                model_attempts=attempts,
                incomplete_responses=incomplete,
                context_metrics=(
                    self.context.metrics.model_copy(deep=True) if self.context else None
                ),
            )
            if self.on_run_finished is not None:
                try:
                    self.on_run_finished(result)
                except (OSError, ValueError):
                    result.status = "artifact_error"
                    result.error = "运行结果保存失败，请检查结果目录；已有操作可能已经完成。"
            return result

        def checkpoint(phase: str) -> RunResult | None:
            """通知外部记录器保存当前边界，保存失败时停止，避免继续执行未记录的操作。"""
            if self.on_checkpoint is not None:
                try:
                    self.on_checkpoint(phase, conversation.snapshot(), rounds)
                except KeyboardInterrupt:
                    return finish("interrupted")
                except (OSError, ValueError):
                    return finish("artifact_error", error="过程记录保存失败，请检查结果目录。")
            return None

        def emit(event: str, details: dict[str, Any]) -> RunResult | None:
            """模型事件独立于工具日志；审计写入失败或用户取消后不继续请求或执行。"""
            if self.on_model_event is not None:
                try:
                    self.on_model_event(event, details)
                except KeyboardInterrupt:
                    return finish("interrupted")
                except (OSError, ValueError):
                    return finish("artifact_error", error="模型请求记录保存失败，已停止运行。")
            return None

        failure = checkpoint("turn_started")
        if failure is not None:
            return failure

        while rounds < self.config.max_rounds:
            if remaining() <= 0:
                return finish("time_limit", error="任务总时限已耗尽。")
            # 仅在剩余20轮和10轮时提醒一次；重试也计入轮数，不额外增加预算。
            rounds_left = self.config.max_rounds - rounds
            if rounds_left in (20, 10):
                tools_left = max(0, self.config.max_tool_calls - tool_count)
                seconds_left = remaining()
                time_left = (
                    "未设置总时限" if seconds_left == float("inf")
                    else f"约{max(0, int(seconds_left))}秒"
                )
                guidance = (
                    "请收敛调查范围，整理已有证据支持的结果；最后10轮预留给提交、"
                    "校验反馈修正和确认完成，不要把首次提交拖到最后一轮。"
                    if rounds_left == 20 else
                    "现在进入最后10轮的提交与修正阶段：停止扩展调查新问题，"
                    "优先提交已有证据支持的结果。提交失败后只修正反馈指出的问题，"
                    "必要时做最小补证或验证；提交成功后及时给出最终答复。"
                )
                conversation.append_user(
                    f"【任务预算提醒】含接下来这次请求，剩余模型请求{rounds_left}轮，"
                    f"剩余可执行工具调用{tools_left}次，剩余总时间：{time_left}。"
                    "模型重试也消耗轮数，一轮可能调用多个工具；实际仍受上述预算限制。"
                    + guidance
                    + "若当前任务是Review，使用submit_findings提交；若是Fix，使用submit_fix提交。"
                    "只使用当前提供的工具，仍须满足原有证据、测试和权限要求；"
                    "不要为赶进度捏造问题、证据或测试结果。"
                )
            # 先准备发送视图；预算拒绝没有发送 API，因此不消耗模型轮数或伪造 usage。
            definitions = self.tools.definitions()
            try:
                request_messages = conversation.snapshot()
                if self.context is not None:
                    request_messages = self.context.prepare(
                        request_messages, definitions, request_round=rounds + 1
                    )
            except ContextBudgetExceeded as error:
                return finish("context_limit", error=str(error))
            except KeyboardInterrupt:
                return finish("interrupted")
            except ModelError as error:
                return finish("model_error", error=str(error))
            except (OSError, ValueError, ToolError):
                return finish("artifact_error", error="上下文工件准备失败，已保留原始历史。")
            rounds += 1
            failure = checkpoint("round_started")
            if failure is not None:
                return failure
            attempt = ModelAttempt(round=rounds, retry_number=retry_number)
            failure = emit("model_request_started", {"attempt": attempt.model_dump(mode="json")})
            if failure is not None:
                return failure
            attempts.append(attempt)
            request_started = time.monotonic()
            try:
                response = self.model.complete(request_messages, definitions)
            except ModelError as error:
                # 请求未返回 usage 时费用未知，不能当作零 Token 或从统计中消失。
                usages.append(TokenUsage())
                attempt.status = "error"
                attempt.elapsed_seconds = round(time.monotonic() - request_started, 4)
                attempt.error_type = error.error_type
                attempt.status_code = error.status_code
                attempt.retryable = error.retryable
                attempt.retry_after_seconds = error.retry_after
                delay = max(
                    reliability.retry_delay_seconds * (2**retry_number),
                    error.retry_after or 0,
                )
                delay = min(delay, reliability.max_retry_delay_seconds)
                server_wait_allowed = (
                    error.retry_after is None
                    or error.retry_after <= reliability.max_retry_delay_seconds
                )
                can_retry = (
                    error.retryable
                    and retry_number < reliability.max_model_retries
                    and rounds < self.config.max_rounds
                    and server_wait_allowed
                    and remaining() > delay
                )
                if not can_retry:
                    attempt.retry_stop_reason = (
                        "not_retryable"
                        if not error.retryable
                        else "retry_limit"
                        if retry_number >= reliability.max_model_retries
                        else "round_limit"
                        if rounds >= self.config.max_rounds
                        else "retry_after_limit"
                        if not server_wait_allowed
                        else "time_limit"
                    )
                attempt.retry_delay_seconds = delay if can_retry else None
                failure = emit(
                    "model_request_failed",
                    {"attempt": attempt.model_dump(mode="json"), "retry_scheduled": can_retry},
                )
                if failure is not None:
                    return failure
                if not can_retry:
                    return finish(
                        "time_limit"
                        if attempt.retry_stop_reason == "time_limit"
                        else "model_error",
                        error=f"{error.error_type}: {error}",
                    )
                # 只再次调用模型：历史、工具计数和已完成写操作均不重放。
                try:
                    time.sleep(delay)
                except KeyboardInterrupt:
                    return finish("interrupted")
                retry_number += 1
                continue
            except KeyboardInterrupt:
                attempt.status = "interrupted"
                attempt.elapsed_seconds = round(time.monotonic() - request_started, 4)
                usages.append(TokenUsage())
                return finish("interrupted")

            attempt.status = "received"
            attempt.elapsed_seconds = round(time.monotonic() - request_started, 4)
            attempt.finish_reason = response.finish_reason
            attempt.usage = response.usage.model_copy(deep=True)
            usages.append(response.usage)
            if self.context is not None:
                self.context.observe_usage(response.usage.input_tokens)
            retry_number = 0
            failure = emit("model_request_finished", {"attempt": attempt.model_dump(mode="json")})
            if failure is not None:
                return failure
            # A truncated or filtered response must never execute partial tool calls.
            if response.finish_reason not in {"stop", "tool_calls"}:
                incomplete.append(response.model_copy(deep=True))
                can_recover = (
                    response.finish_reason == "length"
                    and recoveries < reliability.max_incomplete_recoveries
                    and rounds < self.config.max_rounds
                    and remaining() > 0
                )
                attempt.recovery_scheduled = can_recover
                failure = emit(
                    "model_incomplete",
                    {
                        "response": response.model_dump(mode="json"),
                        "recovery_scheduled": can_recover,
                    },
                )
                if failure is not None:
                    return failure
                if can_recover:
                    recoveries += 1
                    conversation.append_user(
                        "上一响应因输出额度耗尽而不完整，已保存到审计记录；其中工具调用全部未执行。"
                        "不要续写残缺 JSON，也不要假定其中任何动作已经完成。"
                        "请基于此前完整工具观察，减少重复分析，下一次只做一个必要动作，"
                        "或提交简洁且字段齐全的结果。"
                        "Review 仍须 submit_findings，Fix 仍须 submit_fix。"
                    )
                    failure = checkpoint("incomplete_recovery")
                    if failure is not None:
                        return failure
                    continue
                return finish("model_incomplete", error=f"finish_reason={response.finish_reason}")
            ids = [call.id for call in response.tool_calls]
            if len(ids) != len(set(ids)) or seen_ids.intersection(ids):
                return finish("model_error", error="Model returned duplicate tool call IDs.")
            if not response.tool_calls and response.finish_reason == "tool_calls":
                return finish("model_error", error="Model requested tools without any tool calls.")

            conversation.append_assistant(response)
            failure = checkpoint("model_response")
            if failure is not None:
                return failure
            if not response.tool_calls:
                if remaining() <= 0:
                    return finish("time_limit", error="模型响应返回时任务总时限已耗尽。")
                if not response.content or not response.content.strip():
                    return finish("model_incomplete", error="Model returned an empty final answer.")
                if self.completion_validator is not None:
                    # 任务自己定义完成条件，Review 不能仅靠模型声明结束。
                    # Loop 只负责有限反馈，修正仍计入总模型轮数。
                    try:
                        feedback = self.completion_validator.validate_completion(
                            conversation.snapshot()
                        )
                    except KeyboardInterrupt:
                        return finish("interrupted")
                    if feedback is not None:
                        if completion_corrections >= self.config.max_completion_corrections:
                            return finish("validation_failed", error=feedback)
                        completion_corrections += 1
                        conversation.append_user("完成校验未通过：" + feedback)
                        continue
                return finish("completed", text=response.content)

            # Append every observation before the next model request.
            # Tool definitions and execution live in the registry, not this loop.
            seen_ids.update(ids)
            observations: list[tuple[str, ToolResult]] = []
            stopped: RunStatus | None = None
            for call in response.tool_calls:
                if stopped is not None:
                    result = ToolResult(ok=False, error_type=stopped, output="Not executed.")
                elif tool_count >= self.config.max_tool_calls:
                    stopped = "tool_limit"
                    result = ToolResult(
                        ok=False, error_type="tool_limit", output="Tool call budget exhausted."
                    )
                elif remaining() <= 0:
                    stopped = "time_limit"
                    result = ToolResult(
                        ok=False, error_type="time_limit", output="任务总时限耗尽，工具未执行。"
                    )
                else:
                    tool_count += 1
                    try:
                        result = self.tools.execute(call)
                    except KeyboardInterrupt:
                        stopped = "interrupted"
                        result = ToolResult(
                            ok=False, error_type="interrupted", output="Execution interrupted."
                        )
                observations.append((call.id, result))
                tool_result_count += 1
                tool_success_count += int(result.ok)
                # 每个结果返回后立即通知记录器，不能等后续工具执行完才保存。
                if self.on_tool_result is not None and stopped != "artifact_error":
                    try:
                        self.on_tool_result(call, result)
                    except KeyboardInterrupt:
                        stopped = "interrupted"
                    except (OSError, ValueError):
                        stopped = "artifact_error"
                if self.context is not None and stopped != "artifact_error":
                    try:
                        self.context.observe(call, result)
                    except KeyboardInterrupt:
                        stopped = "interrupted"
                    except (OSError, ValueError, ToolError):
                        stopped = "artifact_error"
            # 保存失败或取消时，剩余工具不执行，但仍补齐调用与结果配对。
            conversation.append_results(observations)
            if stopped == "artifact_error":
                return finish(
                    "artifact_error",
                    error="工具观察结果保存失败；已有操作可能完成，请检查结果目录和副本。",
                )
            failure = checkpoint("tools_finished")
            if failure is not None:
                return failure
            if stopped is not None:
                return finish(stopped)

        return finish("round_limit")
