"""读取明确 base/head 版本的代码，签发可用于 finding 的证据 ID。"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from repoharness.contracts import ToolDefinition
from repoharness.review.schemas import ReviewSide
from repoharness.review.session import ReviewSession
from repoharness.review.snapshot import read_text


class ReadReviewFileArgs(BaseModel):
    """限定版本侧别、相对路径和读取范围，默认至多读取 80 行。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    side: ReviewSide = "head"
    path: str = Field(min_length=1, max_length=4096)
    start_line: int = Field(default=1, ge=1, description="1-based 起点，必须存在于文件中。")
    end_line: int | None = Field(
        default=None, ge=1, description="包含终点；省略时最多读80行，超过EOF会明确截到文件末尾。"
    )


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
                "Default: 80 lines; maximum: 200 actual lines and 16000 characters. "
                "An end beyond EOF is clamped and reported; start must exist. "
                "Use total_lines, actual range, next_start_line and error suggested_range. "
                "Do not guess file length."
            ),
            parameters=ReadReviewFileArgs.model_json_schema(),
        )

    def invoke(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """签发实际范围的证据并返回长度、EOF截断与分页元数据；引用协议本身保持不变。"""
        args = ReadReviewFileArgs.model_validate(arguments)
        record = self.review.read_evidence(args.side, args.path, args.start_line, args.end_line)
        total = len(read_text(self.review.snapshot.workspace(args.side).path, record.path)[1])
        return {
            **record.model_dump(mode="json"),
            "total_lines": total,
            "requested_range": {"start_line": args.start_line, "end_line": args.end_line},
            "range_clamped": args.end_line is not None and args.end_line > total,
            "next_start_line": record.end_line + 1 if record.end_line < total else None,
            "max_lines": 200,
            "max_chars": 16000,
        }
