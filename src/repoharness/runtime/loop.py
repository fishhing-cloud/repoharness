"""The learn-claude-code loop, rewritten against provider-neutral interfaces."""

from collections.abc import Callable

from repoharness.context.conversation import Conversation
from repoharness.contracts import (
    Message,
    RunResult,
    RunStatus,
    RuntimeConfig,
    TokenUsage,
    ToolCall,
    ToolResult,
)
from repoharness.models.model_client import ModelClient, ModelError
from repoharness.runtime.completion import CompletionValidator
from repoharness.tools.base import ToolExecutor


class AgentRuntime:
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
    ) -> None:
        self.model = model
        self.tools = tools
        self.system_prompt = system_prompt
        self.config = config or RuntimeConfig()
        self.on_tool_result = on_tool_result
        self.completion_validator = completion_validator
        self.on_run_finished = on_run_finished
        self.on_checkpoint = on_checkpoint

    def run(self, prompt: str, *, conversation: Conversation | None = None) -> RunResult:
        if not prompt.strip():
            raise ValueError("prompt must not be empty.")
        if conversation is None:
            conversation = Conversation(self.system_prompt)
        conversation.append_user(prompt)
        rounds = 0
        tool_count = 0
        # 执行预算仍按实际进入分发器的次数限制；指标包含拒绝和未执行的配对结果。
        tool_result_count = 0
        tool_success_count = 0
        completion_corrections = 0
        usages: list[TokenUsage] = []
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
                except (OSError, ValueError):
                    return finish("artifact_error", error="过程记录保存失败，请检查结果目录。")
            return None

        failure = checkpoint("turn_started")
        if failure is not None:
            return failure

        while rounds < self.config.max_rounds:
            rounds += 1
            failure = checkpoint("round_started")
            if failure is not None:
                return failure
            try:
                response = self.model.complete(conversation.snapshot(), self.tools.definitions())
            except ModelError as error:
                return finish("model_error", error=str(error))
            except KeyboardInterrupt:
                return finish("interrupted")

            usages.append(response.usage)
            # A truncated or filtered response must never execute partial tool calls.
            if response.finish_reason not in {"stop", "tool_calls"}:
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
