"""Provider-neutral data contracts; SDK objects never enter the runtime."""

from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, computed_field, model_validator


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ToolCall(Contract):
    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    # Keep raw JSON so invalid arguments can be returned as a tool observation.
    arguments: str = "{}"


# 文本原文保持字符串，结构化工具结果保持字典或列表。
ToolOutput = str | dict[str, Any] | list[Any]


class ToolResult(Contract):
    """统一工具成功/失败结果；output 不提前编码成 JSON 字符串。"""

    ok: bool
    output: ToolOutput = ""
    error_type: str | None = None


class Message(Contract):
    role: Literal["system", "user", "assistant", "tool"]
    # 普通消息保存文本；工具消息直接保存 ToolResult，发送模型时才编码。
    content: str | ToolResult | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tool_call_id: str | None = None
    provider_metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def check_content_role(self) -> Self:
        """结构化结果只用于 tool 消息，普通用户和模型文本不能混入工具对象。"""
        if self.role != "tool" and isinstance(self.content, ToolResult):
            raise ValueError("只有 tool 消息可以保存 ToolResult。")
        return self


class ToolDefinition(Contract):
    name: str
    description: str
    parameters: dict[str, Any]


class TokenUsage(Contract):
    # None means the provider did not report usage; it is not zero.
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)


class ModelResponse(Contract):
    content: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    finish_reason: str = "stop"
    usage: TokenUsage = Field(default_factory=TokenUsage)
    model: str | None = None
    # Opaque provider state, e.g. Anthropic signed content blocks for the next request.
    provider_metadata: dict[str, Any] = Field(default_factory=dict)


TaskMode = Literal["normal", "review", "fix"]


class RuntimeConfig(Contract):
    max_rounds: int = Field(default=64, gt=0)
    max_tool_calls: int = Field(default=128, gt=0)
    max_completion_corrections: int = Field(default=2, ge=0, le=8)


RunStatus = Literal[
    "completed",
    "round_limit",
    "tool_limit",
    "model_error",
    "model_incomplete",
    "interrupted",
    "validation_failed",
    "artifact_error",
]


class RunResult(Contract):
    status: RunStatus
    final_text: str = ""
    rounds: int = 0
    tool_counts: int = Field(default=0, ge=0)
    # None 表示旧工件没有记录成功数，不能把缺失值当成零。
    tool_success_count: int | None = Field(default=None, ge=0)
    messages: list[Message] = Field(default_factory=list)
    usages: list[TokenUsage] = Field(default_factory=list)
    error: str | None = None

    @model_validator(mode="after")
    def check_tool_metrics(self) -> Self:
        """成功次数不能大于调用总数，防止损坏的工件生成超过 100% 的成功率。"""
        if self.tool_success_count is not None and self.tool_success_count > self.tool_counts:
            raise ValueError("工具成功次数不能大于工具调用总数")
        return self

    @computed_field  # type: ignore[prop-decorator]
    @property
    def tool_success_rate(self) -> float | None:
        """按成功 ToolResult 数除以全部已处理调用；没有调用或旧记录缺失时不计算。"""
        if not self.tool_counts or self.tool_success_count is None:
            return None
        return self.tool_success_count / self.tool_counts

    def tool_metrics(self) -> dict[str, int | float | None]:
        """供工作报告与独立评测复用同一组工具统计字段，避免各处自行计算。"""
        return {
            "tool_calls": self.tool_counts,
            "tool_success_count": self.tool_success_count,
            "tool_success_rate": self.tool_success_rate,
        }
