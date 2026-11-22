"""一个 GitHub 任务的准备状态；仓库就绪后才创建原有 Fix/Review 会话。"""

from collections.abc import Callable, Sequence
from typing import Any

from repoharness.context.results import ResultStore
from repoharness.contracts import Message, ToolCall, ToolResult
from repoharness.environments.manager import load_hint
from repoharness.environments.session import EnvironmentTestRunner, TaskEnvironment
from repoharness.execution.config import TaskConfig
from repoharness.execution.docker_cli import DockerCLI
from repoharness.execution.docker_runner import DockerTestRunner
from repoharness.fix.patch import PatchSnapshot
from repoharness.fix.schemas import FixInput
from repoharness.fix.session import FixSession
from repoharness.integrations.github.source import GitHubSource
from repoharness.repositories.prepare import RepositoryPreparer
from repoharness.repositories.review import GitReviewSession, create_git_review
from repoharness.settings import Settings
from repoharness.tools.base import ToolError
from repoharness.workspaces.copy_workspace import TaskWorkspace


class GitHubTaskState:
    """持有真实任务对象，工具定义固定，准备过程不会动态增加模型工具。"""

    def __init__(
        self,
        settings: Settings,
        workspace: TaskWorkspace,
        config: TaskConfig,
        source: GitHubSource,
        store: ResultStore,
    ) -> None:
        """初始工作区为空，普通文件工具由前置策略阻止提前使用。"""
        self.settings = settings
        self.workspace = workspace
        self.config = config
        self.source = source
        self.store = store
        self.preparer = RepositoryPreparer(workspace, source)
        self.environment: TaskEnvironment | None = None
        self.runner: EnvironmentTestRunner | None = None
        self.review: GitReviewSession | None = None
        self.fix: FixSession | None = None
        self.on_prepared: Callable[[dict[str, Any]], None] | None = None
        self.observations: dict[str, tuple[ToolCall, ToolResult]] = {}
        self.archived_diff_paths: dict[str, tuple[str, int]] = {}
        self.ready = False

    def prepare(self) -> dict[str, Any]:
        """幂等装配固定仓库、按需测试环境和原任务验证器，失败可以在同一任务中重试。"""
        prepared = self.preparer.prepare()
        if self.ready:
            return dict(prepared, reused=True)
        cache = (
            self.settings.environment_cache or self.workspace.run_dir.parent / "environment-cache"
        )
        if cache.resolve().is_relative_to(self.workspace.path):
            raise ToolError("invalid_cache_path", "环境缓存不能位于任务工作区内。")
        hint = (
            load_hint(self.settings.environment_config)
            if self.settings.environment_config
            else None
        )
        environment = TaskEnvironment(
            self.workspace,
            self.config,
            hint=hint,
            automatic=self.settings.auto_environment,
            cache=cache,
            cli_factory=lambda: DockerCLI(self.settings.docker_backend, self.settings.wsl_distro),
        )
        self.environment = environment
        self.config = environment.config
        self.runner = EnvironmentTestRunner(
            environment,
            lambda config: DockerTestRunner(
                self.workspace, config, environment.cli_factory(), capture_full_output=True
            ),
        )
        metadata = self.source.metadata
        assert metadata is not None
        if self.settings.task_mode == "review":
            self.review = create_git_review(self.workspace, self.preparer.git, prepared, metadata)
        else:
            target = self.source.settings.target
            body = metadata.get("body") or "Issue 未提供正文，请结合标题和评论分析。"
            if not isinstance(body, str):
                raise ToolError("invalid_github_metadata", "Issue 正文类型无效。")
            suffix = "\n[正文超长；使用 github_issue 或 read_tool_result 读取完整任务。]"
            issue = FixInput(
                task_id=f"{target.owner}__{target.repo}-{target.number}"[:100],
                title=metadata["title"][:300],
                description=body if len(body) <= 12000 else body[:11800] + suffix,
                source_url=target.url,
            )
            self.fix = FixSession(self.workspace, self.config, self.runner, issue=issue)
            self.fix.snapshot = PatchSnapshot(
                self.workspace,
                self.config,
                base_commit=prepared["starting_commit"],
            )
            self.fix.save()
        self.ready = True
        if self.on_prepared:
            self.on_prepared(prepared)
        return prepared

    def require_review(self) -> GitReviewSession:
        """返回本任务实际审查会话，未准备或模式错误不是空审查结果。"""
        if self.review is None:
            raise ToolError("repository_not_prepared", "请先调用 prepare_repository。")
        return self.review

    def require_fix(self) -> FixSession:
        """返回本任务实际修复会话，防止使用其他任务的补丁或测试状态。"""
        if self.fix is None:
            raise ToolError("repository_not_prepared", "请先调用 prepare_repository。")
        return self.fix

    def observe(self, call: ToolCall, result: ToolResult) -> None:
        """保留工具来源映射，真实测试和提交观察仍交给原任务会话。"""
        self.observations[call.id] = (call, result)
        if self.review:
            self.review.observe_tool(call, result)
        if self.fix:
            self.fix.observe_tool(call, result)
        if call.name == "git_diff" and result.ok and isinstance(result.output, dict):
            if result.output.get("comparison_kind") == "versions":
                return
            identifier = self.store.calls.get(call.id)
            path = result.output.get("path")
            if identifier and isinstance(path, str):
                self.archived_diff_paths[identifier] = (path, int(result.output.get("offset", 0)))

    def delivered(self, messages: Sequence[Message]) -> None:
        """只根据模型实际接收的发送视图登记 diff，预览遗漏与后台缓存不会冒充已读。"""
        if self.review is None:
            return
        for call_id, (call, result) in self.observations.items():
            if call.name == "git_diff" and result.ok and isinstance(result.output, dict):
                if result.output.get("comparison_kind") == "versions":
                    continue
                identifier = self.store.calls.get(call_id)
                path = result.output.get("path")
                if identifier and isinstance(path, str):
                    self.archived_diff_paths[identifier] = (
                        path,
                        int(result.output.get("offset", 0)),
                    )
        for message in messages:
            if message.role != "tool" or not isinstance(message.content, ToolResult):
                continue
            data = message.content.output
            if not message.content.ok or not isinstance(data, dict) or data.get("omitted"):
                continue
            observed = self.observations.get(message.tool_call_id or "")
            if observed is None:
                continue
            call = observed[0]
            original = observed[1].output
            if isinstance(original, dict) and original.get("comparison_kind") == "versions":
                continue
            if (
                call.name == "git_diff"
                and isinstance(data.get("path"), str)
                and isinstance(data.get("diff"), str)
            ):
                self.review.delivered(data["path"], int(data.get("offset", 0)), data["diff"])
            elif call.name == "read_tool_result" and data.get("section") == "diff":
                source = self.archived_diff_paths.get(str(data.get("result_id")))
                if source and isinstance(data.get("content"), str):
                    self.review.delivered(
                        source[0], source[1] + int(data.get("offset", 0)), data["content"]
                    )

    def validate_completion(self, messages: Sequence[Message]) -> str | None:
        """未准备时明确要求工具动作；准备后完全复用原有证据或最新测试校验。"""
        if not self.ready:
            return "请先读取 GitHub 任务并调用 prepare_repository，不能把尚未准备的仓库报告为完成。"
        task = self.review or self.fix
        assert task is not None
        return task.validate_completion(messages)
