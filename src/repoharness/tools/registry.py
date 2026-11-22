"""注册固定工具集合，按执行前 Hook、工具执行、执行后 Hook 的顺序分发调用。"""

from collections.abc import Iterable

from repoharness.contracts import ToolCall, ToolDefinition, ToolOutput, ToolResult
from repoharness.permissions.policy import ToolPolicy
from repoharness.tools.base import Tool


class ToolRegistry:
    """保存工具与 schema 快照，只编排执行流程；检查和结果转换交给策略。"""

    def __init__(self, tools: Iterable[Tool] = (), *, policy: ToolPolicy | None = None) -> None:
        """注册固定工具；未指定任务策略时，使用保留通用参数和错误处理的基础策略。"""
        self.policy = policy if policy is not None else ToolPolicy()
        self._tools: dict[str, Tool] = {}
        self._definitions: list[ToolDefinition] = []
        for tool in tools:
            self.register(tool)

    def register(self, tool: Tool) -> None:
        """保存工具和定义的独立快照，拒绝同名工具覆盖已有实现。"""
        definition = tool.definition.model_copy(deep=True)
        name = definition.name
        if name in self._tools:
            raise ValueError(f"Duplicate tool registration: {name}")
        self._tools[name] = tool
        self._definitions.append(definition)

    def definitions(self) -> list[ToolDefinition]:
        """返回 schema 副本，避免模型适配器或调用者意外改动注册表。"""
        return [definition.model_copy(deep=True) for definition in self._definitions]

    def close(self) -> None:
        """释放具备连接资源的工具；普通本地工具无需实现 close。"""
        for tool in self._tools.values():
            close = getattr(tool, "close", None)
            if callable(close):
                close()

    def execute(self, call: ToolCall) -> ToolResult:
        """前置检查通过才执行；普通异常交后置 Hook 转换，用户中断继续向 Runtime 传播。"""
        output: ToolOutput = ""
        error: Exception | None = None
        try:
            tool, arguments = self.policy.before_tool(call, self._tools)
            output = tool.invoke(arguments)
        except Exception as failure:
            error = failure
        return self.policy.after_tool(call, output=output, error=error)
