"""Concrete model client using the official OpenAI and Anthropic Python SDKs."""

from typing import Any, Literal, Sequence, cast

import anthropic
import openai

from repoharness.contracts import Message, ModelResponse, ToolDefinition
from repoharness.models import anthropic_message_adapter, openai_message_adapter
from repoharness.models.errors import ModelError as ModelError


class ModelClient:
    """Both SDK calls live in complete(); the Loop always receives ModelResponse."""

    def __init__(
        self,
        *,
        api_format: Literal["openai", "anthropic"],
        api_key: str,
        model: str,
        base_url: str | None = None,
        timeout: float = 120,
        max_tokens: int = 8192,
    ) -> None:
        if api_format not in {"openai", "anthropic"}:
            raise ValueError("REPOHARNESS_API_FORMAT must be openai or anthropic.")
        if not api_key.strip():
            raise ValueError("Set REPOHARNESS_API_KEY before calling a model.")
        if timeout <= 0 or max_tokens <= 0:
            raise ValueError("timeout and max_tokens must be positive.")
        if not model.strip():
            raise ValueError("REPOHARNESS_MODEL must not be empty.")
        if not base_url:
            raise ValueError("REPOHARNESS_BASE_URL must not be empty.")

        self.api_format = api_format
        self.model = model
        self.max_tokens = max_tokens
        # The already encoded history lives in this client, only in memory.
        self._encoded_source: list[Message] = []
        self._encoded_system = ""
        self._encoded_messages: list[dict[str, Any]] = []
        self._encoded_tools: list[dict[str, Any]] | None = None
        self.client: openai.OpenAI | anthropic.Anthropic
        if api_format == "openai":
            self.client = openai.OpenAI(
                api_key=api_key,
                base_url=base_url,
                timeout=timeout,
                max_retries=0,
            )
        if api_format == "anthropic":
            self.client = anthropic.Anthropic(
                api_key=api_key,
                base_url=base_url,
                timeout=timeout,
                max_retries=0,
            )

    def complete(
        self, messages: Sequence[Message], tools: Sequence[ToolDefinition]
    ) -> ModelResponse:
        """Call one official SDK and normalize its reply for the shared Loop."""
        try:
            system, wire = self._encode_new_messages(messages)
            # Tools are fixed for this client's lifetime; encode them only once.
            if self._encoded_tools is None:
                adapter = (
                    openai_message_adapter
                    if self.api_format == "openai"
                    else anthropic_message_adapter
                )
                self._encoded_tools = [
                    adapter.encode_tool(tool.model_copy(deep=True)) for tool in tools
                ]

            params: dict[str, Any] = {
                "model": self.model,
                "messages": wire,
                "max_tokens": self.max_tokens,
            }
            if self._encoded_tools:
                params["tools"] = self._encoded_tools
            if self.api_format == "openai":
                client = cast(openai.OpenAI, self.client)
                response = client.chat.completions.create(**params, stream=False)
                return openai_message_adapter.decode_response(
                    response.model_dump(exclude_unset=True)
                )

            client_anthropic = cast(anthropic.Anthropic, self.client)
            if system:
                params["system"] = system
            response_anthropic = client_anthropic.messages.create(**params, stream=False)
            return anthropic_message_adapter.decode_response(
                response_anthropic.model_dump(exclude_unset=True)
            )
        except (openai.APIStatusError, anthropic.APIStatusError) as error:
            raise ModelError(f"Model HTTP error: {error.status_code}.") from error
        except (openai.APIConnectionError, anthropic.APIConnectionError) as error:
            raise ModelError("Model connection failed or timed out.") from error
        except (openai.APIError, anthropic.APIError) as error:
            raise ModelError("Model SDK request failed.") from error
        except (ValueError, AttributeError) as error:
            raise ModelError("Model SDK returned an invalid response.") from error

    def _encode_new_messages(self, messages: Sequence[Message]) -> tuple[str, list[dict[str, Any]]]:
        """Encode the new suffix, then combine it with the cached wire history."""
        append_only = len(messages) >= len(self._encoded_source) and all(
            old == new for old, new in zip(self._encoded_source, messages)
        )
        start = len(self._encoded_source) if append_only else 0
        system = self._encoded_system if append_only else ""
        wire = list(self._encoded_messages) if append_only else []
        added = messages[start:]
        if not added and append_only:
            return system, wire

        # Do not commit partial state if encoding an invalid suffix raises.
        if self.api_format == "openai":
            wire.extend(openai_message_adapter.encode_message(message) for message in added)
        if self.api_format == "anthropic":
            extra_system, extra_wire = anthropic_message_adapter.encode_messages(added)
            system = "\n\n".join(part for part in (system, extra_system) if part)
            if wire and extra_wire and wire[-1]["role"] == extra_wire[0]["role"]:
                # Copy on merge so a previous request keeps its original content.
                wire[-1] = {
                    "role": wire[-1]["role"],
                    "content": wire[-1]["content"] + extra_wire[0]["content"],
                }
                extra_wire = extra_wire[1:]
            wire.extend(extra_wire)

        # Copy only new source messages; later caller edits must invalidate cache.
        source = list(self._encoded_source) if append_only else []
        source.extend(message.model_copy(deep=True) for message in added)
        self._encoded_source, self._encoded_system, self._encoded_messages = source, system, wire
        return system, list(wire)
