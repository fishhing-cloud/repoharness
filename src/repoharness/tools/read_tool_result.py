"""分段回读本次运行已登记的工具原文，不开放任意工件文件访问。"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from repoharness.context.results import ResultStore
from repoharness.contracts import ToolDefinition


class ReadToolResultArgs(BaseModel):
    """使用结果 ID 和字符偏移翻页；测试完整日志通过 test_log 节读取。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    result_id: str = Field(pattern=r"^tool-result-[0-9]{3,}$", max_length=80)
    section: Literal["output", "arguments", "test_log", "diff", "quote"] = "output"
    offset: int = Field(default=0, ge=0)
    max_chars: int = Field(default=4000, ge=1, le=8000)


class ReadToolResultTool:
    """复用上下文管理器的公开结果索引，隐藏测试和评测输出没有登记入口。"""

    def __init__(self, store: ResultStore) -> None:
        """绑定当前会话的结果存储，不允许模型切换运行目录。"""
        self.store = store

    @property
    def definition(self) -> ToolDefinition:
        """说明原始成功状态、分页位置以及测试日志是否被存储限额截断。"""
        return ToolDefinition(
            name="read_tool_result",
            description=(
                "Read a registered tool-result ID from this run. Use section=output for "
                "the original output, test_log for a registered test log, or diff/quote for "
                "the exact original code field; arguments recovers the original tool arguments. "
                "The returned page may be smaller than max_chars to fit its full envelope. "
                "Offsets count characters; follow next_offset. original_ok is the old "
                "tool's status, not this read's status. source_truncated means the saved "
                "log is incomplete. This tool cannot issue new review evidence IDs."
            ),
            parameters=ReadToolResultArgs.model_json_schema(),
        )

    def invoke(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """校验参数后回读原文，未知 ID、越界和工件损坏由 Registry 统一返回错误。"""
        args = ReadToolResultArgs.model_validate(arguments)
        return self.store.read(
            args.result_id, args.section, args.offset, args.max_chars,
            max_result_chars=self.store.config.tool_result_chars,
        )
