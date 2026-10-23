"""读取明确 base/head 版本的代码，签发可用于 finding 的证据 ID。"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from repoharness.contracts import ToolDefinition
from repoharness.review.schemas import ReviewSide
from repoharness.review.session import ReviewSession


class ReadReviewFileArgs(BaseModel):
    """限定版本侧别、相对路径和读取范围，默认至多读取 80 行。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    side: ReviewSide = "head"
    path: str = Field(min_length=1, max_length=4096)
    start_line: int = Field(default=1, ge=1)
    end_line: int | None = Field(default=None, ge=1)


class ReadReviewFileTool:
    """版本化代码读取；普通 read_file 的文本不能自行冒充已签发的证据。"""

    def __init__(self, review: ReviewSession) -> None:
        """绑定固定快照和证据存储。"""
        self.review = review

    @property
    def definition(self) -> ToolDefinition:
        """向模型说明 evidence ID、行号和代码原文的用途。"""
        return ToolDefinition(
            name="read_review_file",
            description=(
                "Read fixed base/head code and receive an evidence id, path, line range, "
                "file hash and exact quote. Use these ids in submit_findings. "
                "Default: 80 lines; maximum: 200 lines and 16000 characters."
            ),
            parameters=ReadReviewFileArgs.model_json_schema(),
        )

    def invoke(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """签发实际读取的代码证据，超限或版本变化时拒绝返回不准确引用。"""
        args = ReadReviewFileArgs.model_validate(arguments)
        return self.review.read_evidence(
            args.side, args.path, args.start_line, args.end_line
        ).model_dump(mode="json")
