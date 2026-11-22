"""上下文预算和统计；估算值与 API 实际 Token 用量分开保存。"""

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ContextConfig(BaseModel):
    """控制单条工具结果、整个请求和输出工件大小，不启用模型摘要。"""

    model_config = ConfigDict(extra="forbid")
    history_trigger_tokens: int = Field(default=48000, ge=512)
    recent_tool_batches: int = Field(default=4, ge=1)
    max_input_tokens: int = Field(default=160000, ge=1024)
    model_context_tokens: int | None = Field(default=None, ge=2048)
    safety_margin_tokens: int = Field(default=4096, ge=0)
    tool_result_chars: int = Field(default=6000, ge=2000, le=64000)
    test_result_chars: int = Field(default=4000, ge=2000, le=64000)
    max_result_bytes: int = Field(default=2 * 1024 * 1024, ge=4096)
    max_store_bytes: int = Field(default=32 * 1024 * 1024, ge=4096)

    @model_validator(mode="after")
    def check_storage(self) -> Self:
        """单个工件上限不能超过本次运行的工件总上限。"""
        if self.max_result_bytes > self.max_store_bytes:
            raise ValueError("max_result_bytes 不能超过 max_store_bytes")
        return self

    def input_limit(self, max_output_tokens: int) -> int:
        """可选声明模型窗口后，预留最大输出与安全余量。"""
        limit = self.max_input_tokens
        if self.model_context_tokens is not None:
            limit = min(
                limit,
                self.model_context_tokens - max_output_tokens - self.safety_margin_tokens,
            )
        if limit <= 0:
            raise ValueError("模型窗口不足以容纳输出预算和安全余量")
        if self.history_trigger_tokens >= limit:
            raise ValueError("history_trigger_tokens 必须小于有效输入上限")
        return limit


class ContextMetrics(BaseModel):
    """记录工具预览和请求预算，实际用量仍只读取 RunResult.usages。"""

    requests_prepared: int = 0
    persisted_results: int = 0
    previewed_results: int = 0
    reread_calls: int = 0
    history_trigger_tokens: int = 48000
    last_before_history_estimated_input_tokens: int = 0
    history_compacted_results: int = 0
    history_archive_skips: int = 0
    last_new_history_saved_wire_bytes: int = 0
    last_state_wire_bytes: int = 0
    budget_exceeded: int = 0
    peak_estimated_input_tokens: int = 0
    last_estimated_input_tokens: int = 0
    last_original_wire_bytes: int = 0
    last_prepared_wire_bytes: int = 0
    last_input_limit: int = 0
    estimate_method: str = "wire_utf8_bytes_div_3_with_usage_calibration"
    calibration_factor: float = 1.0


class ProgressItem(BaseModel):
    """模型记录的候选或修复假设；不作为测试通过或提交成功的权威结论。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(min_length=1, max_length=60)
    summary: str = Field(min_length=1, max_length=600)
    status: Literal["investigating", "confirmed", "resolved", "dismissed"] = "investigating"
    source_ids: list[str] = Field(default_factory=list, max_length=8)
