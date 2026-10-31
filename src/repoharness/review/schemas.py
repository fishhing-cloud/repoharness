"""定义审查输入与输出协议，不依赖模型 SDK、工具分发器或 Runtime。"""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

ReviewSide = Literal["base", "head"]
EvidenceId = Annotated[str, Field(min_length=1, max_length=100)]


class ReviewInput(BaseModel):
    """描述基准目录和 PR 意图；head 目录继续使用应用的 WORKSPACE 配置。"""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=300)
    description: str = Field(min_length=1, max_length=12000)
    base_path: str = Field(min_length=1, max_length=4096)
    base_label: str = Field(default="base", min_length=1, max_length=100)
    head_label: str = Field(default="head", min_length=1, max_length=100)
    source_kind: Literal["synthetic", "historical", "user_provided"] = "user_provided"
    source_url: str | None = Field(default=None, max_length=2000)


class Finding(BaseModel):
    """一个候选问题；定位应落在变更行，代码证据必须来自受控读取工具。"""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    path: str = Field(min_length=1, max_length=4096)
    side: ReviewSide = "head"
    start_line: int = Field(ge=1, description="变更行上的问题锚点，行号从1开始。")
    end_line: int = Field(
        ge=1, description="包含终点，范围必须为1–20行；长代码上下文另用 evidence_ids 引用。"
    )
    severity: Literal["critical", "high", "medium", "low"]
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=4000)
    impact: str = Field(min_length=1, max_length=2000)
    suggestion: str = Field(min_length=1, max_length=2000)
    evidence_ids: list[EvidenceId] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def check_location(self) -> Self:
        """要求定位范围有效且足够聚焦，防止把整个文件作为问题位置。"""
        if self.end_line < self.start_line or self.end_line - self.start_line >= 20:
            raise ValueError("问题位置应是连续的 1–20 行，且 end_line 不小于 start_line")
        if len(set(self.evidence_ids)) != len(self.evidence_ids):
            raise ValueError("同一 finding 中不能重复引用证据")
        return self


class SubmitFindingsArgs(BaseModel):
    """一次提交完整 finding 集合；空集合表示未发现确认问题，不保证仓库无缺陷。"""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    summary: str = Field(min_length=1, max_length=4000)
    findings: list[Finding] = Field(default_factory=list, max_length=50)
    limitations: list[Annotated[str, Field(min_length=1, max_length=1000)]] = Field(
        default_factory=list, max_length=20
    )


class CodeEvidence(BaseModel):
    """绑定一次实际读取的版本、文件哈希、行范围和原始代码片段。"""

    model_config = ConfigDict(extra="forbid", frozen=True)
    id: str
    side: ReviewSide
    path: str
    start_line: int
    end_line: int
    file_sha256: str
    snapshot_version: str
    quote: str
