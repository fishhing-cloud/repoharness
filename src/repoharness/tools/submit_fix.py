"""提交修复说明并触发最新补丁的隔离验证，不接受模型提供的测试结论。"""

from typing import Any

from pydantic import ConfigDict, Field

from repoharness.contracts import ToolDefinition
from repoharness.fix.schemas import Detail
from repoharness.fix.schemas import SubmitFixArgs as FixSubmission
from repoharness.fix.session import FixSession


class SubmitFixArgs(FixSubmission):
    """提交修复摘要、具体改动和未解决事项，不接收模型声称的测试状态。"""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    summary: str = Field(min_length=1, max_length=4000)
    changes: list[Detail] = Field(min_length=1, max_length=50)
    unresolved_issues: list[Detail] = Field(default_factory=list, max_length=30)


class SubmitFixTool:
    """将修复说明交给 FixSession，测试失败继续作为模型可读取的工具反馈。"""

    def __init__(self, fix: FixSession) -> None:
        """绑定固定任务、补丁基准和可信测试入口。"""
        self.fix = fix

    @property
    def definition(self) -> ToolDefinition:
        """要求先提交再结束，明确选择范围、最新补丁重测与隐藏评分的区别。"""
        return ToolDefinition(
            name="submit_fix",
            description=(
                "Environment preparation failure permits an explicitly UNVERIFIED submission; "
                "actual test failures still block. "
                "Submit summary, changes and unresolved_issues after editing production code. "
                "Choose targets yourself: directories, Python files or pytest node IDs. "
                "Omitted targets or [] uses project defaults. Reruns tests on the current patch "
                "even if run_tests "
                "already passed. Failure returns real output for correction. "
                "Mandatory before finishing. Tests/config must remain unchanged."
            ),
            parameters=SubmitFixArgs.model_json_schema(),
        )

    def invoke(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """严格校验说明字段，执行完成验证并返回程序生成的补丁和报告位置。"""
        submission = SubmitFixArgs.model_validate(arguments)
        return self.fix.submit(submission)
