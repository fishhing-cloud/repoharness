"""Map a tool name to its implementation, converting failures into observations."""

import json
from typing import Iterable

from pydantic import ValidationError

from repoharness.contracts import ToolCall, ToolDefinition, ToolResult
from repoharness.tools.base import Tool


class ToolRegistry:
    def __init__(self, tools: Iterable[Tool] = ()) -> None:
        self._tools: dict[str, Tool] = {}
        self._definitions: list[ToolDefinition] = []
        for tool in tools:
            self.register(tool)

    def register(self, tool: Tool) -> None:
        definition = tool.definition.model_copy(deep=True)
        name = definition.name
        if name in self._tools:
            raise ValueError(f"Duplicate tool registration: {name}")
        self._tools[name] = tool
        self._definitions.append(definition)

    def definitions(self) -> list[ToolDefinition]:
        return [definition.model_copy(deep=True) for definition in self._definitions]

    def execute(self, call: ToolCall) -> ToolResult:
        tool = self._tools.get(call.name)
        if tool is None:
            return ToolResult(
                ok=False, error_type="unknown_tool", output=f"Unknown tool: {call.name}"
            )
        try:
            arguments = json.loads(call.arguments)
        except (ValueError, TypeError):
            return ToolResult(
                ok=False, error_type="invalid_arguments", output="Arguments must be valid JSON."
            )
        if not isinstance(arguments, dict):
            return ToolResult(
                ok=False, error_type="invalid_arguments", output="Arguments must be a JSON object."
            )
        try:
            return ToolResult(ok=True, output=tool.invoke(arguments))
        except ValidationError:
            return ToolResult(
                ok=False,
                error_type="invalid_arguments",
                output="Arguments do not match the tool parameter schema.",
            )
        except PermissionError:
            return ToolResult(
                ok=False,
                error_type="permission_denied",
                output="File access denied by workspace policy or operating system.",
            )
        except Exception as error:
            # The error is an observation, not a reason to crash the agent loop.
            return ToolResult(
                ok=False,
                error_type="execution_error",
                output=f"Tool failed: {type(error).__name__}.",
            )
