"""查看当前修复补丁，不允许模型指定原仓库写入路径。"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from repoharness.contracts import ToolDefinition
from repoharness.fix.session import FixSession


class GetFixDiffArgs(BaseModel):
    """可选文件路径与正文分页参数；比较基准始终是任务初始副本。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    path: str | None = Field(default=None, min_length=1, max_length=4096)
    offset: int = Field(default=0, ge=0, le=1000000000)
    max_chars: int = Field(default=12000, ge=1, le=32000)


class GetFixDiffTool:
    """为 Agent 提供修改列表、版本和分页 diff，供提交前自查。"""

    def __init__(self, fix: FixSession) -> None:
        """绑定当前修复状态，不额外创建工作副本。"""
        self.fix = fix

    @property
    def definition(self) -> ToolDefinition:
        """说明补丁始终相对初始版本，长结果应按 next_offset 续读。"""
        return ToolDefinition(
            name="get_fix_diff",
            description=(
                "Read changed files and current patch against the initial task snapshot. "
                "Optionally filter by path; paginate diff using next_offset. "
                "Does not apply a patch."
            ),
            parameters=GetFixDiffArgs.model_json_schema(),
        )

    def invoke(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """校验参数并返回当前真实 diff，失败由 Registry 统一转换为 ToolResult。"""
        args = GetFixDiffArgs.model_validate(arguments)
        return self.fix.get_diff(args.path, args.offset, args.max_chars)
