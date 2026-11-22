"""让模型通过受审计的本地工具准备固定 Git 仓库。"""

from typing import Any

from pydantic import BaseModel, ConfigDict

from repoharness.contracts import ToolDefinition
from repoharness.tasks.github_state import GitHubTaskState


class PrepareRepositoryArgs(BaseModel):
    """准备参数来自可信配置和固定 MCP 元数据，模型不能传路径、Git 命令或任意 URL。"""

    model_config = ConfigDict(extra="forbid", strict=True)


class PrepareRepositoryTool:
    """准备幂等副本，重复调用返回同一任务，不覆盖已经发生的编辑。"""

    def __init__(self, task: GitHubTaskState) -> None:
        """绑定单一任务的仓库准备状态。"""
        self.task = task

    @property
    def definition(self) -> ToolDefinition:
        """声明准备后才允许文件、diff 和测试工具。"""
        return ToolDefinition(
            name="prepare_repository",
            description=(
                "Prepare the bound GitHub task repository after reading its issue or PR. "
                "Fix freezes one starting commit; "
                "Review freezes base/head and bounded required history. "
                "Idempotent: reuses this task copy. "
                "Does not stage, commit, push, install dependencies or run tests."
            ),
            parameters=PrepareRepositoryArgs.model_json_schema(),
        )

    def invoke(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """只有参数校验和准备执行，权限检查保留在 Registry 前置策略中。"""
        PrepareRepositoryArgs.model_validate(arguments)
        return self.task.prepare()
