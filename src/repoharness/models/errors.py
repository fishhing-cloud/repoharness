"""Errors shared by the concrete client and format converters."""


class ModelError(Exception):
    """模型失败的安全分类；Runtime 据此决定是否重试，不记录 SDK 原始错误正文。"""

    def __init__(
        self,
        message: str,
        *,
        error_type: str = "model_error",
        retryable: bool = False,
        status_code: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        """默认错误不可重试；仅连接、超时及明确的临时 HTTP 状态可由客户端标记重试。"""
        super().__init__(message)
        self.error_type = error_type
        self.retryable = retryable
        self.status_code = status_code
        self.retry_after = retry_after
