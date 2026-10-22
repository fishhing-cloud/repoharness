"""Provider-neutral data contracts; SDK objects never enter the runtime."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ToolCall(Contract):
    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    # Keep raw JSON so invalid arguments can be returned as a tool observation.
    arguments: str = "{}"


class Message(Contract):
    role: Literal["system", "user", "assistant", "tool"]
    content: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tool_call_id: str | None = None
    provider_metadata: dict[str, Any] = Field(default_factory=dict)


class ToolDefinition(Contract):
    name: str
    description: str
    parameters: dict[str, Any]


class TokenUsage(Contract):
    # None means the provider did not report usage; it is not zero.
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)


class ModelResponse(Contract):
    content: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    finish_reason: str = "stop"
    usage: TokenUsage = Field(default_factory=TokenUsage)
    model: str | None = None
    # Opaque provider state, e.g. Anthropic signed content blocks for the next request.
    provider_metadata: dict[str, Any] = Field(default_factory=dict)


class ToolResult(Contract):
    ok: bool
    output: str = ""
    error_type: str | None = None


TaskMode = Literal["normal", "review", "fix"]


class RuntimeConfig(Contract):
    max_rounds: int = Field(default=32, gt=0)
    max_tool_calls: int = Field(default=64, gt=0)
    max_completion_corrections: int = Field(default=2, ge=0, le=8)


RunStatus = Literal[
    "completed",
    "round_limit",
    "tool_limit",
    "model_error",
    "model_incomplete",
    "interrupted",
    "validation_failed",
    "artifact_error",
]


class RunResult(Contract):
    status: RunStatus
    final_text: str = ""
    rounds: int = 0
    tool_counts: int = 0
    messages: list[Message] = Field(default_factory=list)
    usages: list[TokenUsage] = Field(default_factory=list)
    error: str | None = None
