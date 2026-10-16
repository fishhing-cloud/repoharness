"""Non-streaming Chat Completions adapter for Qwen and compatible endpoints."""

import json
import socket
from typing import Any, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from pydantic import ValidationError

from repoharness.contracts import Message, ModelResponse, TokenUsage, ToolCall, ToolDefinition
from repoharness.models.base import ModelError


def encode_message(message: Message) -> dict[str, Any]:
    wire: dict[str, Any] = {"role": message.role, "content": message.content}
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
    return {
        "type": "function",
        "function": tool.model_dump(),
    }


def decode_response(payload: dict[str, Any]) -> ModelResponse:
    try:
        choice = payload["choices"][0]
        assistant = choice["message"]
        calls = [
            ToolCall(
                id=item["id"],
                name=item["function"]["name"],
                arguments=item["function"]["arguments"],
            )
            for item in assistant.get("tool_calls") or []
        ]
        usage = payload.get("usage") or {}
        return ModelResponse(
            content=assistant.get("content"),
            tool_calls=calls,
            finish_reason=choice["finish_reason"],
            model=payload.get("model"),
            usage=TokenUsage(
                input_tokens=usage.get("prompt_tokens"),
                output_tokens=usage.get("completion_tokens"),
            ),
        )
    except (KeyError, IndexError, TypeError, AttributeError, ValidationError) as error:
        raise ModelError("Provider returned an invalid Chat Completions response.") from error


class CompatibleModel:
    def __init__(
        self,
        *,
        api_key: str,
        model: str = "qwen-plus",
        base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1",
        timeout: float = 60,
        max_tokens: int = 4096,
    ) -> None:
        if not api_key.strip():
            raise ValueError("Set REPOHARNESS_API_KEY before selecting the Qwen model.")
        parsed = urlparse(base_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("base_url must be an HTTP(S) endpoint without credentials or query.")
        if timeout <= 0 or max_tokens <= 0:
            raise ValueError("timeout and max_tokens must be positive.")
        self.api_key = api_key
        self.model = model
        self.endpoint = base_url
        self.timeout = timeout
        self.max_tokens = max_tokens

    def complete(
        self, messages: Sequence[Message], tools: Sequence[ToolDefinition]
    ) -> ModelResponse:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [encode_message(message) for message in messages],
            "max_tokens": self.max_tokens,
            "stream": False,
        }
        if tools:
            payload["tools"] = [encode_tool(tool) for tool in tools]
        request = Request(
            self.endpoint,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                raw = json.loads(response.read().decode("utf-8"))
        except HTTPError as error:
            # Do not echo response bodies, request headers, or credentials.
            raise ModelError(f"Model HTTP error: {error.code}.") from error
        except (URLError, socket.timeout, OSError) as error:
            raise ModelError("Model connection failed or timed out.") from error
        except (ValueError, UnicodeError) as error:
            raise ModelError("Model response was not valid UTF-8 JSON.") from error
        if not isinstance(raw, dict):
            raise ModelError("Model response must be a JSON object.")
        return decode_response(raw)
