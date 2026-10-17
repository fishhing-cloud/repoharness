"""Scripted responses exercise the real runtime; they do not measure model quality."""

from collections import deque
from copy import deepcopy
from typing import Sequence

from repoharness.contracts import Message, ModelResponse, ToolDefinition
from repoharness.models.model_client import ModelClient, ModelError


class ScriptedModel(ModelClient):
    def __init__(self, responses: Sequence[ModelResponse]) -> None:
        self._responses = deque(response.model_copy(deep=True) for response in responses)
        self.requests: list[tuple[list[Message], list[ToolDefinition]]] = []

    def complete(
        self, messages: Sequence[Message], tools: Sequence[ToolDefinition]
    ) -> ModelResponse:
        self.requests.append((deepcopy(list(messages)), deepcopy(list(tools))))
        if not self._responses:
            raise ModelError("ScriptedModel has no response left.")
        return self._responses.popleft().model_copy(deep=True)
