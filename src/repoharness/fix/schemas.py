"""定义文件化 Issue 与修复提交字段；补丁和测试结论由程序生成。"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field
from repoharness.execution.selection import TestTarget

Detail = Annotated[str, Field(min_length=1, max_length=2000)]


class FixInput(BaseModel):
    """保存用户提供的 Issue 信息；测试命令、权限和参考补丁不属于输入字段。"""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True, frozen=True)
    task_id: str = Field(min_length=1, max_length=100)
    title: str = Field(min_length=1, max_length=300)
    description: str = Field(min_length=1, max_length=12000)
    reproduction: list[Detail] = Field(default_factory=list, max_length=30)
    expected_behavior: str = Field(default="", max_length=4000)
    source_kind: Literal["synthetic", "historical", "user_provided"] = "user_provided"
    source_url: str | None = Field(default=None, min_length=1, max_length=2000)


class SubmitFixArgs(BaseModel):
    """提交说明和待重跑的公开测试目标；程序执行测试，不接受模型声称的通过状态。"""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    summary: str = Field(min_length=1, max_length=4000)
    changes: list[Detail] = Field(min_length=1, max_length=50)
    unresolved_issues: list[Detail] = Field(default_factory=list, max_length=30)
    targets: list[TestTarget] = Field(default_factory=list, max_length=16)
