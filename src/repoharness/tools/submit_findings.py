"""提交结构化审查结果；报告路径由程序决定，模型不能向任意位置写报告。"""

from typing import Annotated, Any

from pydantic import ConfigDict, Field, ValidationError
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
                " Each finding anchors 1-20 inclusive lines; evidence may span more lines. "
                "Required finding fields: path, side, start_line, end_line, severity, title, "
                "description, impact, suggestion, evidence_ids. Report one root cause per finding."
            ),
            parameters=SubmitFindingsArgs.model_json_schema(),
        )

    def invoke(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """先校验 schema，再校验版本和证据，成功后生成 JSON 与 Markdown 报告。"""
        try:
            submission = SubmitFindingsArgs.model_validate(arguments)
        except ValidationError as error:
            from repoharness.tools.base import ToolError

            raise ToolError(
                "invalid_arguments",
                "提交字段不完整或定位范围不合法，请按具体字段修正后重试。",
                output={
                    "message": "保留已经确认的问题，只修正下列字段；不要重新猜测 evidence id。",
                    "issues": [
                        {
                            "field": ".".join(str(part) for part in item["loc"]),
                            "type": item["type"],
                            "message": item["msg"],
                        }
                        for item in error.errors(include_input=False, include_context=False)[:8]
                    ],
                    "required_finding_fields": list(Finding.model_fields),
                    "location_rule": "每条 finding 的 start_line 到 end_line 含端点共1–20行。",
                    "evidence_rule": "使用实际 read_review_file 的证据ID，覆盖同侧问题位置。",
                },
            ) from None
        return self.review.submit(submission)
