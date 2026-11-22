"""统一本地快照与 GitHub 任务的 diff 入口，比较范围始终绑定当前任务。"""

from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from repoharness.contracts import ToolDefinition
from repoharness.fix.session import FixSession
from repoharness.review.session import ReviewSession
from repoharness.tools.base import ToolError


class GitDiffArgs(BaseModel):
    """固定版本下的文件选择和正文分页；Git 操作不作为任意参数暴露。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    from_version: str | None = Field(default=None, pattern=r"^[0-9a-f]{40}$")
    to_version: str | None = Field(default=None, pattern=r"^[0-9a-f]{40}$")

    @model_validator(mode="after")
    def paired_versions(self) -> "GitDiffArgs":
        """模型必须成对指定两个完整版本，禁止隐式混合当前工作区。"""
        if (self.from_version is None) != (self.to_version is None):
            raise ValueError("from_version 与 to_version 必须同时填写")
        return self

    path: str | None = Field(default=None, min_length=1, max_length=4096)
    offset: int = Field(default=0, ge=0, le=1000000000)
    limit: int = Field(default=20, ge=1, le=50)
    max_chars: int = Field(default=3000, ge=1, le=32000)


class GitDiffTool:
    """按绑定模式委托真实任务；GitHub 延迟准备，本地快照复用已装配会话。"""

    def __init__(
        self,
        task_mode: Literal["review", "fix"],
        session: Callable[[], ReviewSession | FixSession],
    ) -> None:
        """模式与会话获取方式由装配层绑定，模型不能更换模式、仓库或比较版本。"""
        self.task_mode = task_mode
        self.session = session

    @property
    def definition(self) -> ToolDefinition:
        """用同一入口查看范围和分页 diff，明确缓存不等同于读完。"""
        return ToolDefinition(
            name="git_diff",
            description=(
                "Read task diff by default; optionally set BOTH from_version and to_version "
                "to registered Git tree IDs for historical comparison. "
                "Explicit comparisons never count as formal PR diff coverage. "
                "Review: no path lists changed files; path reads that file diff. "
                "Fix: no path lists changes and current patch; path filters it. "
                "Versions are task-bound. Follow next_offset; "
                "cached or omitted text is not fully read."
            ),
            parameters=GitDiffArgs.model_json_schema(),
        )

    def invoke(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """复用任务输出协议，保持现有版本、证据、预览和回读处理。"""
        args = GitDiffArgs.model_validate(arguments)
        session = self.session()
        if self.task_mode == "review" and isinstance(session, ReviewSession):
            return session.get_diff(**args.model_dump())
        if self.task_mode != "fix" or not isinstance(session, FixSession):
            raise ToolError("task_binding_mismatch", "diff 工具的模式与绑定会话不一致。")
        data = session.get_diff(**args.model_dump())
        data.update(starting_commit=session.snapshot.base_commit, version_kind="git_tree")
        return data
