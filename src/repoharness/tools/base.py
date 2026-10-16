from typing import Any, Protocol

from repoharness.contracts import ToolCall, ToolDefinition, ToolResult


class Tool(Protocol):
    @property
    def definition(self) -> ToolDefinition: ...

    def invoke(self, arguments: dict[str, Any]) -> str: ...


class ToolExecutor(Protocol):
    def definitions(self) -> list[ToolDefinition]: ...

    def execute(self, call: ToolCall) -> ToolResult: ...
