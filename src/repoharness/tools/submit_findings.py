"""提交结构化审查结果；报告路径由程序决定，模型不能向任意位置写报告。"""

from typing import Annotated, Any

from pydantic import ConfigDict, Field

from repoharness.contracts import ToolDefinition
from repoharness.review.schemas import Finding
from repoharness.review.schemas import SubmitFindingsArgs as ReviewSubmission
from repoharness.review.session import ReviewSession


class SubmitFindingsArgs(ReviewSubmission):
    """一次提交完整 finding 集合；空集合表示未发现确认问题，不保证仓库无缺陷。"""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    summary: str = Field(min_length=1, max_length=4000)
    findings: list[Finding] = Field(default_factory=list, max_length=50)
    limitations: list[Annotated[str, Field(min_length=1, max_length=1000)]] = Field(
        default_factory=list, max_length=20
    )


class SubmitFindingsTool:
    """将候选 finding 交给程序校验，失败时返回可以修正的工具错误。"""

    def __init__(self, review: ReviewSession) -> None:
        """绑定本次审查状态和报告工件目录。"""
        self.review = review

    @property
    def definition(self) -> ToolDefinition:
        """固定 finding 字段，要求文件、侧别、行号、影响、建议和证据引用。"""
        return ToolDefinition(
            name="submit_findings",
            description=(
                "Submit the complete review: summary, findings, limitations. "
                "Each finding must reference issued evidence ids and actual changed lines. "
                "Submit findings=[] for no confirmed issues. This is mandatory before finishing. "
                "A valid citation does not prove a bug is real."
            ),
            parameters=SubmitFindingsArgs.model_json_schema(),
        )

    def invoke(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """先校验 schema，再校验版本和证据，成功后生成 JSON 与 Markdown 报告。"""
        submission = SubmitFindingsArgs.model_validate(arguments)
        return self.review.submit(submission)
