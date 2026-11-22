"""保存测试过程证据；退出成功只表示配置命令成功，不等于缺陷已正确修复。"""

from typing import Any

from pydantic import BaseModel, Field

from repoharness.execution.selection import TestSelection


class ExecutionResult(BaseModel):
    """关联测试入口、实际命令、容器状态、输出与执行时的工作区版本。"""

    entry: str
    argv: list[str] = Field(default_factory=list)
    selection: TestSelection | None = None
    ok: bool = False
    exit_code: int | None = None
    error_type: str | None = None
    output: str = ""
    output_truncated: bool = False
    output_log: str | None = None
    output_bytes: int | None = None
    output_saved_bytes: int | None = None
    output_log_truncated: bool | None = None
    timed_out: bool = False
    workspace_version: str = Field(description="执行时的代码版本；新运行使用 Git tree ID。")
    image_id: str | None = None
    container_id: str | None = None
    isolation: dict[str, Any] = Field(default_factory=dict)
    report_path: str = ""
    reports: dict[str, str] = Field(default_factory=dict)
