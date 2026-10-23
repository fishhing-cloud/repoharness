"""In-memory conversation context shared across user turns."""

from copy import deepcopy
from typing import Sequence

from repoharness.contracts import Message, ModelResponse, ToolResult


class Conversation:
    def __init__(self, system_prompt: str, user_prompt: str | None = None) -> None:
        self._messages = [Message(role="system", content=system_prompt)]
        if user_prompt is not None:
            self.append_user(user_prompt)

    def append_user(self, prompt: str) -> None:
        self._messages.append(Message(role="user", content=prompt))

    def snapshot(self) -> list[Message]:
        return [message.model_copy(deep=True) for message in self._messages]

    def append_assistant(self, response: ModelResponse) -> None:
        self._messages.append(
            Message(
                role="assistant",
                content=response.content,
                tool_calls=[call.model_copy(deep=True) for call in response.tool_calls],
                provider_metadata=deepcopy(response.provider_metadata),
            )
        )

    def append_results(self, results: Sequence[tuple[str, ToolResult]]) -> None:
        """保存工具结果对象的独立副本，避免消息在进入模型或日志前被重复编码。"""
        self._messages.extend(
            Message(role="tool", tool_call_id=call_id, content=result.model_copy(deep=True))
            for call_id, result in results
        )
