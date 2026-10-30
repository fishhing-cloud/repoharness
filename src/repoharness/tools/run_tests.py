"""让模型自主选择公开测试范围，并在受控 Docker 执行器中运行或收集测试。"""

from typing import Any

from repoharness.contracts import ToolDefinition
from repoharness.execution.base import TestRunner
from repoharness.execution.selection import TestSelection
from repoharness.tools.base import ToolError
from repoharness.workspaces.copy_workspace import TaskWorkspace


class RunTestsArgs(TestSelection):
    """模型仅选择相对目录、文件、pytest node ID 或收集开关，不能传 Shell 命令。"""


class RunTestsTool:
    """运行模型选择的现有公开测试；收集成功与测试执行成功分开记录。"""

    def __init__(self, workspace: TaskWorkspace, runner: TestRunner) -> None:
        """绑定同一任务的副本和执行器；权限由 Registry 检查，入口来自执行器可信配置。"""
        if runner.workspace != workspace:
            raise ValueError("测试工具与 Docker 执行器必须使用同一个任务工作区。")
        self.workspace = workspace
        self.runner = runner

    @property
    def definition(self) -> ToolDefinition:
        """描述通用选择能力，不把人工挑选的测试入口或文件作为定位提示。"""
        return ToolDefinition(
            name="run_tests",
            description=(
                "Run public repository tests inside Docker. Choose targets yourself using "
                "repository-relative directories, Python files or pytest node IDs. "
                "Omit targets or use [] for project defaults. Use collect_only=true to discover "
                "pytest node IDs; collection does NOT run tests. No shell commands or options. "
                "Target filtering currently supports pytest; other frameworks support defaults. "
                "Reports actual argv, output, selection and workspace version. No host fallback."
            ),
            parameters=RunTestsArgs.model_json_schema(),
        )

    def invoke(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """严格解析选择、运行仓库入口，失败仍将真实结构化结果交回模型。"""
        selection = RunTestsArgs.model_validate(arguments)
        entry = next(iter(self.runner.config.tests), None)
        if entry is None:
            raise ToolError("missing_test_configuration", "未发现仓库测试框架，请补充环境信息。")
        result = self.runner.execute(entry, selection=selection)
        output = result.model_dump(mode="json")
        if not result.ok:
            raise ToolError(
                result.error_type or "tests_failed",
                "测试未通过，请查看结构化执行结果。",
                output=output,
            )
        return output
