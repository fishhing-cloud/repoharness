"""The learn-claude-code loop, rewritten against provider-neutral interfaces."""

from collections.abc import Callable

from repoharness.context.conversation import Conversation
from repoharness.contracts import (
    RunResult,
    RunStatus,
    RuntimeConfig,
    TokenUsage,
    ToolCall,
    ToolResult,
)
from repoharness.models.model_client import ModelClient, ModelError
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
    ) -> None:
        self.model = model
        self.tools = tools
        self.system_prompt = system_prompt
        self.config = config or RuntimeConfig()
        self.on_tool_result = on_tool_result

    def run(self, prompt: str, *, conversation: Conversation | None = None) -> RunResult:
        if not prompt.strip():
            raise ValueError("prompt must not be empty.")
        if conversation is None:
            conversation = Conversation(self.system_prompt)
        conversation.append_user(prompt)
        rounds = 0
        tool_count = 0
        usages: list[TokenUsage] = []
        seen_ids = {call.id for message in conversation.snapshot() for call in message.tool_calls}

        def finish(
            status: RunStatus,
            *,
            text: str = "",
            error: str | None = None,
        ) -> RunResult:
            return RunResult(
                status=status,
                final_text=text,
                error=error,
                rounds=rounds,
                tool_counts=tool_count,
                messages=conversation.snapshot(),
                usages=usages,
            )

        while rounds < self.config.max_rounds:
            rounds += 1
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
            if not response.tool_calls:
                if not response.content or not response.content.strip():
                    return finish("model_incomplete", error="Model returned an empty final answer.")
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
            conversation.append_results(observations)
            if self.on_tool_result is not None:
                for call, (_, observation) in zip(response.tool_calls, observations, strict=True):
                    self.on_tool_result(call, observation)
            if stopped is not None:
                return finish(stopped)

        return finish("round_limit")
