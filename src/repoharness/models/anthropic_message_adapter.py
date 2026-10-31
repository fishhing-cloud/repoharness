"""Pure Anthropic-format conversion; HTTP calls live in ModelClient.complete()."""

import json
from copy import deepcopy
from typing import Any, Sequence

from pydantic import ValidationError
from repoharness.contracts import (
    Message,
    ModelResponse,
    TokenUsage,
    ToolCall,
    ToolDefinition,
    ToolResult,
)
from repoharness.models.errors import ModelError

STOP_REASONS = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "tool_use": "tool_calls",
    "max_tokens": "length",
    "model_context_window_exceeded": "context_window_exceeded",
}


def encode_messages(messages: Sequence[Message]) -> tuple[str, list[dict[str, Any]]]:
    """Move system out of messages, and group tool results into one user turn."""
    system: list[str] = []
    wire: list[dict[str, Any]] = []
    for message in messages:
        if message.role == "system":
            if isinstance(message.content, str) and message.content:
                system.append(message.content)
            continue
        role = "user" if message.role == "tool" else message.role
        blocks: list[dict[str, Any]] = []
        if message.role == "tool":
            if not message.tool_call_id:
                raise ModelError("Anthropic tool results require a tool_call_id.")
            observation = message.content
            result: dict[str, Any] = {
                "type": "tool_result",
                "tool_use_id": message.tool_call_id,
                "content": observation.model_dump_json()
                if isinstance(observation, ToolResult)
                else observation or "",
            }
            if isinstance(observation, ToolResult) and not observation.ok:
                result["is_error"] = True
            blocks.append(result)
        elif message.role == "assistant" and "anthropic" in message.provider_metadata:
            # Preserve signed thinking blocks and original content order exactly.
            blocks = deepcopy(message.provider_metadata["anthropic"]["content"])
        else:
            if isinstance(message.content, str) and message.content:
                blocks.append({"type": "text", "text": message.content})
            for call in message.tool_calls:
                try:
                    arguments = json.loads(call.arguments)
                except ValueError as error:
                    raise ModelError(
                        "Cannot replay invalid tool JSON in Anthropic format."
                    ) from error
                if not isinstance(arguments, dict):
                    raise ModelError("Anthropic tool input must be a JSON object.")
                blocks.append(
                    {"type": "tool_use", "id": call.id, "name": call.name, "input": arguments}
                )
        if wire and wire[-1]["role"] == role:
            wire[-1]["content"].extend(blocks)
        else:
            wire.append({"role": role, "content": blocks})
    return "\n\n".join(system), wire


def encode_tool(tool: ToolDefinition) -> dict[str, Any]:
    return {"name": tool.name, "description": tool.description, "input_schema": tool.parameters}


def decode_response(payload: dict[str, Any]) -> ModelResponse:
    """Map stop_reason before Loop checks finish_reason or executes tools."""
    try:
        blocks = payload["content"]
        if not isinstance(blocks, list):
            raise ValueError("content must be an array")
        reason = payload["stop_reason"]
        if not isinstance(reason, str):
            raise ValueError("stop_reason is required")
        complete = STOP_REASONS.get(reason, reason) in {"stop", "tool_calls"}
        texts: list[str] = []
        calls: list[ToolCall] = []
        for block in blocks:
            if block["type"] == "text":
                if not isinstance(block["text"], str):
                    raise ValueError("text must be a string")
                texts.append(block["text"])
            elif block["type"] == "tool_use" and complete:
                if not isinstance(block["input"], dict):
                    raise ValueError("tool input must be an object")
                calls.append(
                    ToolCall(
                        id=block["id"],
                        name=block["name"],
                        arguments=json.dumps(block["input"], ensure_ascii=False, allow_nan=False),
                    )
                )
        raw_usage = payload.get("usage") or {}
        usage = TokenUsage(
            input_tokens=raw_usage.get("input_tokens"),
            output_tokens=raw_usage.get("output_tokens"),
        )
        cached = [
            raw_usage.get("cache_read_input_tokens", 0),
            raw_usage.get("cache_creation_input_tokens", 0),
        ]
        if any(type(count) is not int or count < 0 for count in cached):
            raise ValueError("cache usage must be non-negative integers")
        if usage.input_tokens is not None:
            usage.input_tokens += sum(cached)
        return ModelResponse(
            content="\n".join(texts) if texts else None,
            tool_calls=calls,
            finish_reason=STOP_REASONS.get(reason, reason),
            usage=usage,
            model=payload.get("model"),
            provider_metadata={
                "anthropic": {
                    "content": deepcopy(blocks),
                    "stop_reason": reason,
                    "usage": deepcopy(raw_usage),
                }
            },
        )
    except (KeyError, TypeError, AttributeError, ValueError, ValidationError) as error:
        raise ModelError("Provider returned an invalid Anthropic Messages response.") from error
