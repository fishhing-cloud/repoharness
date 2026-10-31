"""Pure OpenAI-format conversion; HTTP calls live in ModelClient.complete()."""

from copy import deepcopy
from typing import Any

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


def encode_message(message: Message) -> dict[str, Any]:
    # 工具结果只在协议出口转换为文本，普通消息保持原文。
    content = (
        message.content.model_dump_json()
        if isinstance(message.content, ToolResult)
        else message.content
    )
    wire: dict[str, Any] = {"role": message.role, "content": content}
    if message.tool_calls:
        wire["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": call.arguments},
            }
            for call in message.tool_calls
        ]
    if message.tool_call_id is not None:
        wire["tool_call_id"] = message.tool_call_id
    return wire


def encode_tool(tool: ToolDefinition) -> dict[str, Any]:
    return {"type": "function", "function": tool.model_dump()}


def decode_response(payload: dict[str, Any]) -> ModelResponse:
    """Normalize text, native tool calls and usage for AgentRuntime.run()."""
    try:
        choice = payload["choices"][0]
        assistant = choice["message"]
        reason = choice["finish_reason"]
        if assistant.get("refusal"):
            reason = "refusal"
        complete = reason in {"stop", "tool_calls"}
        # 截断时 name/arguments/id 也可能不完整，只保存原文，不把它解析成可执行调用。
        calls = [
            ToolCall(
                id=item["id"],
                name=item["function"]["name"],
                # Keep malformed argument JSON as text: the registry returns error feedback.
                arguments=item["function"]["arguments"],
            )
            for item in (assistant.get("tool_calls") or [])
            if complete
        ]
        content = assistant.get("content")
        if isinstance(content, list):
            content = "\n".join(block["text"] for block in content if block["type"] == "text")
        usage = payload.get("usage") or {}
        return ModelResponse(
            content=content,
            tool_calls=calls,
            finish_reason=reason,
            model=payload.get("model"),
            usage=TokenUsage(
                input_tokens=usage.get("prompt_tokens"),
                output_tokens=usage.get("completion_tokens"),
            ),
            provider_metadata={"openai": {"incomplete_message": deepcopy(assistant)}}
            if not complete
            else {},
        )
    except (KeyError, IndexError, TypeError, AttributeError, ValidationError) as error:
        raise ModelError("Provider returned an invalid Chat Completions response.") from error
