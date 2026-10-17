"""提供不访问网络的脚本模型，只验证运行时控制流，不衡量真实模型能力。"""

from collections import deque
from copy import deepcopy
from typing import Sequence

from repoharness.contracts import Message, ModelResponse, ToolDefinition
from repoharness.models.model_client import ModelClient, ModelError


class ScriptedModel(ModelClient):
    """按顺序返回预设回复，并记录主循环实际传入的消息和工具定义。"""

    def __init__(self, responses: Sequence[ModelResponse]) -> None:
        """独立复制预设回复；不创建 SDK 客户端，也不读取 API 密钥。"""
        self._responses = deque(response.model_copy(deep=True) for response in responses)
        self.requests: list[tuple[list[Message], list[ToolDefinition]]] = []

    def complete(
        self, messages: Sequence[Message], tools: Sequence[ToolDefinition]
    ) -> ModelResponse:
        """记录输入并取出下一条回复；脚本耗尽时按模型失败结束。"""
        self.requests.append((deepcopy(list(messages)), deepcopy(list(tools))))
        if not self._responses:
            raise ModelError("ScriptedModel has no response left.")
        return self._responses.popleft().model_copy(deep=True)
