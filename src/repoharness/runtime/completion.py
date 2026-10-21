"""任务可选的完成检查接口；共享 Loop 不需要导入 Review 或 Fix 业务模块。"""

from collections.abc import Sequence
from typing import Protocol

from repoharness.contracts import Message


class CompletionValidator(Protocol):
    """检查模型是否满足任务完成条件，普通工具执行流程保持不变。"""

    def validate_completion(self, messages: Sequence[Message]) -> str | None:
        """通过返回 None；未通过返回给模型的修正提示，不把自由文本当作有效提交。"""
        ...
