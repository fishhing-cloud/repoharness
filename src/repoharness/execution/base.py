"""固定测试入口的公共执行接口，工具和任务不依赖具体环境准备方式。"""

from typing import Protocol

from repoharness.execution.config import TaskConfig
from repoharness.execution.result import ExecutionResult
from repoharness.execution.selection import TestSelection
from repoharness.workspaces.copy_workspace import TaskWorkspace


class TestRunner(Protocol):
    """手工 Docker 执行器与按需准备执行器遵守同一个工作协议。"""

    workspace: TaskWorkspace
    config: TaskConfig

    def execute(
        self, entry_name: str, *, selection: TestSelection | None = None
    ) -> ExecutionResult:
        """执行可信入口或模型选择的测试范围；不把任意命令交给模型，不回退宿主。"""
        ...
