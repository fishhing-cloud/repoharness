"""把模型选择的测试入口交给 Docker 执行器，失败时仍返回结构化反馈。"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from repoharness.contracts import ToolDefinition
from repoharness.execution.docker_runner import DockerTestRunner
from repoharness.tools.base import ToolError
from repoharness.workspaces.copy_workspace import TaskWorkspace


class RunTestsArgs(BaseModel):
    """模型只允许传入口名，不能传命令、环境变量、镜像、路径或 Docker 参数。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    entry: str = Field(min_length=1, max_length=80)


class RunTestsTool:
    """执行可信测试入口，结果绑定当前副本版本，环境不可用时明确失败。"""

    def __init__(self, workspace: TaskWorkspace, runner: DockerTestRunner) -> None:
        """绑定同一任务的副本和执行器；权限由 Registry 检查，入口来自执行器可信配置。"""
        if runner.workspace != workspace:
            raise ValueError("测试工具与 Docker 执行器必须使用同一个任务工作区。")
        self.workspace = workspace
        self.runner = runner

    @property
    def definition(self) -> ToolDefinition:
        """列出可选入口，schema 不暴露任意命令执行参数。"""
        entries = ", ".join(self.runner.config.tests) or "none configured"
        return ToolDefinition(
            name="run_tests",
            description=(
                "Run a configured test entry only inside Docker. Entries: " + entries + ". "
                "No host fallback. Reports exit code, output, isolation and workspace version."
            ),
            parameters=RunTestsArgs.model_json_schema(),
        )

    def invoke(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """校验入口后执行；测试失败和环境失败均以失败观察结果交回模型。"""
        args = RunTestsArgs.model_validate(arguments)
        result = self.runner.execute(args.entry)
        output = result.model_dump(mode="json")
        if not result.ok:
            raise ToolError(
                result.error_type or "tests_failed",
                "测试未通过，请查看结构化执行结果。",
                output=output,
            )
        return output
