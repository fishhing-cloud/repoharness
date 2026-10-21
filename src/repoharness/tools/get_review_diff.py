"""暴露当前审查任务的固定 diff，不允许模型传入任意版本或仓库。"""

import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from repoharness.contracts import ToolDefinition
from repoharness.review.session import ReviewSession


class GetReviewDiffArgs(BaseModel):
    """先分页列出变更文件，再按 path 分页读取单个文件的 diff。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    path: str | None = Field(default=None, min_length=1, max_length=4096)
    offset: int = Field(default=0, ge=0, le=10000000)
    limit: int = Field(default=20, ge=1, le=50)
    max_chars: int = Field(default=12000, ge=1, le=32000)


class GetReviewDiffTool:
    """只读取已固定的审查范围，返回版本哈希及明确的分页位置。"""

    def __init__(self, review: ReviewSession) -> None:
        """绑定本次 Review，不提供由模型更换 base/head 的入口。"""
        self.review = review

    @property
    def definition(self) -> ToolDefinition:
        """说明无 path 列变更文件、有 path 读 diff 的调用方式。"""
        return ToolDefinition(
            name="get_review_diff",
            description=(
                "Read the fixed review scope. Without path: paginate changed files. "
                "With path: read that file's diff; follow next_offset. Versions cannot change."
            ),
            parameters=GetReviewDiffArgs.model_json_schema(),
        )

    def invoke(self, arguments: dict[str, Any]) -> str:
        """检查参数后读取固定 diff，错误继续由 Registry 后置 Hook 转为 ToolResult。"""
        args = GetReviewDiffArgs.model_validate(arguments)
        return json.dumps(
            self.review.get_diff(args.path, args.offset, args.limit, args.max_chars),
            ensure_ascii=False,
        )
