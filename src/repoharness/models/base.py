from typing import Protocol, Sequence

from repoharness.contracts import Message, ModelResponse, ToolDefinition


class ModelError(Exception):
    """A transport or response error, safe to display without request credentials."""


class ModelClient(Protocol):
    def complete(
        self, messages: Sequence[Message], tools: Sequence[ToolDefinition]
    ) -> ModelResponse:
        """Return one assistant turn; do not execute tools."""
        ...
