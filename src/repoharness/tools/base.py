"""定义工具、分发器接口，以及可以直接反馈给模型的预期失败。"""

from typing import Any, Protocol

from repoharness.contracts import ToolCall, ToolDefinition, ToolResult


class ToolError(Exception):
    """工具内部抛出的预期失败，由 after_tool 转换为 ToolResult，不作为返回值。"""

    def __init__(self, error_type: str, message: str) -> None:
        """保存对模型可见的错误说明，不包含底层异常或宿主敏感信息。"""
        super().__init__(message)
        self.error_type = error_type


class Tool(Protocol):
    """约定工具提供参数 schema，并将一次执行结果返回为文本。"""

    @property
    def definition(self) -> ToolDefinition:
        """返回工具名称、用途和参数约束，供模型选择调用。"""
        ...

    def invoke(self, arguments: dict[str, Any]) -> str:
        """校验并执行一次调用；正常返回文本，预期失败抛异常交给 after_tool 转换。"""
        ...


class ToolExecutor(Protocol):
    """供 Runtime 使用的工具集合接口，隔离循环与具体文件操作。"""

    def definitions(self) -> list[ToolDefinition]:
        """返回当前工具定义的独立快照。"""
        ...

    def execute(self, call: ToolCall) -> ToolResult:
        """执行一次调用，成功与普通失败都只返回 ToolResult；用户中断继续向上传播。"""
        ...
