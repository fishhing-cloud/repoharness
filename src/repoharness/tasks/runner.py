"""日常交互与评测共用的任务装配和执行入口；不读取答案或计算评测指标。"""

import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from repoharness.context.conversation import Conversation
from repoharness.context.manager import ContextManager
from repoharness.context.state import TaskContextState
from repoharness.contracts import (
    RunResult,
    RuntimeConfig,
    TaskMode,
    ToolCall,
    ToolResult,
)
from repoharness.environments.manager import load_hint
from repoharness.environments.schemas import EnvironmentHint
from repoharness.environments.session import TaskEnvironment
from repoharness.execution.config import TaskConfig, load_task_config
from repoharness.execution.docker_cli import DockerCLI
from repoharness.models.model_client import ModelClient
from repoharness.permissions.policy import PermissionPolicy
from repoharness.runtime.loop import AgentRuntime
from repoharness.sessions.recorder import SessionRecorder
from repoharness.settings import Settings
from repoharness.tasks.setup import TaskSetup, configure_task, validate_mode
from repoharness.tools.base import ToolError
from repoharness.tools.registry import ToolRegistry
from repoharness.tools.task_state import TaskStateTool
from repoharness.workspaces.copy_workspace import TaskWorkspace, create_workspace


@dataclass(frozen=True)
class RunArtifact:
    """返回本次运行的工作结果和实际执行配置，评分由调用方单独完成。"""

    run_dir: Path
    mode: TaskMode
    result: RunResult
    execution: TaskConfig


@dataclass
class TaskSession:
    """一个工作副本对应一个会话；三个工作模式共享相同运行机制。"""

    runtime: AgentRuntime
    workspace: TaskWorkspace
    task: TaskSetup
    environment: TaskEnvironment
    task_mode: TaskMode

    def prepare_environment(self) -> TaskConfig:
        """允许评测在调用 Agent 前准备环境；日常工具也调用同一份环境服务。"""
        return self.environment.prepare()

    def close(self) -> None:
        """非交互调用方可显式释放 MCP 连接，普通本地任务的工具关闭为空操作。"""
        if isinstance(self.runtime.tools, ToolRegistry):
            self.runtime.tools.close()

    def run(self, prompt: str, *, conversation: Conversation | None = None) -> RunArtifact:
        """执行共享 Loop 并返回工件，不在结束回调中调用任何数据集评测器。"""
        result = self.runtime.run(prompt, conversation=conversation)
        return RunArtifact(
            self.workspace.run_dir,
            self.task_mode,
            result,
            self.environment.config.model_copy(deep=True),
        )


def build_task_session(
    settings: Settings,
    *,
    on_tool_result: Callable[[ToolCall, ToolResult], None] | None = None,
    execution_config: TaskConfig | None = None,
    environment_hint: EnvironmentHint | None = None,
    origin: Literal["work", "benchmark"] = "work",
) -> TaskSession:
    """固定输入、复制仓库并装配公共组件；环境只做静态发现，模型尚未发送请求。"""
    if settings.github is not None:
        if origin == "benchmark":
            raise ValueError("评测继续使用固定数据集输入，不接入在线 GitHub 任务。")
        from repoharness.tasks.github import build_github_session

        return build_github_session(
            settings, on_tool_result=on_tool_result, execution_config=execution_config
        )
    validate_mode(settings)
    config = execution_config or (
        TaskConfig()
        if settings.task_mode == "normal"
        else load_task_config(settings.task_config_path)
    )
    #  对于环境：传参 > 环境变量配置 > 仓库内约定文件 > 没有就自动发现，
    hint = environment_hint
    if hint is None:
        hint_path = settings.environment_config
        if hint_path is None:
            candidate = settings.workspace / ".repoharness/environment.json"
            if candidate.is_file():
                if candidate.is_symlink() or not candidate.resolve().is_relative_to(
                    settings.workspace.resolve()
                ):
                    raise ValueError("仓库环境配置路径越界")
                hint_path = candidate
        if hint_path is not None:
            hint = load_hint(hint_path)
    workspace = create_workspace(
        settings.workspace, settings.runs_dir or Path(tempfile.gettempdir()) / "repoharness-runs"
    )
    cache = settings.environment_cache or workspace.run_dir.parent / "environment-cache"
    if cache.resolve().is_relative_to(
        settings.workspace.resolve()
    ) or cache.resolve().is_relative_to(workspace.path):
        raise ValueError("环境缓存必须位于原仓库和任务副本之外")
    environment = TaskEnvironment(
        workspace,
        config,
        hint=hint,
        automatic=settings.auto_environment,
        cache=cache,
        cli_factory=lambda: DockerCLI(settings.docker_backend, settings.wsl_distro),
    )
    config = environment.config
    task = configure_task(settings, workspace, config, environment=environment)
    initial_state: dict[str, str] = {}
    if task.fix is not None:
        initial_state["workspace_version"] = workspace.version()
    elif task.review is not None:
        initial_state = {
            "base_version": task.review.snapshot.base_version,
            "head_version": task.review.snapshot.head_version,
        }
    context_state = TaskContextState(settings.task_mode, initial_state)
    task.tools.append(TaskStateTool(context_state))
    tools = ToolRegistry(task.tools, policy=PermissionPolicy(workspace, settings.task_mode, config))
    model = ModelClient(
        api_format=settings.api_format,
        api_key=settings.api_key,
        model=settings.model,
        base_url=settings.base_url,
        max_tokens=settings.max_output_tokens,
        timeout=settings.reliability.model_timeout_seconds,
    )
    limits = RuntimeConfig(
        max_rounds=settings.max_rounds,
        max_tool_calls=settings.max_tool_calls,
        max_completion_corrections=settings.max_completion_corrections,
        reliability=settings.reliability,
    )
    recorder = SessionRecorder(
        workspace,
        settings.task_mode,
        {
            "origin": origin,
            "task_mode": settings.task_mode,
            "model": settings.model,
            "api_format": settings.api_format,
            "max_output_tokens": settings.max_output_tokens,
            "model_client_type": type(model).__name__,
            "runtime": limits.model_dump(),
            "context": settings.context.model_dump(),
            "tools": [tool.name for tool in tools.definitions()],
            "environment_report": str(environment.report),
            "execution": config.model_dump(mode="json") if settings.task_mode != "normal" else None,
        },
    )
    context = ContextManager(
        task.result_store,
        api_format=settings.api_format,
        max_output_tokens=settings.max_output_tokens,
        on_event=recorder.observe_context,
        task_state=context_state,
        max_rounds=settings.max_rounds,
    )
    # 环境状态变化时，统一交给记录器保存。
    environment.on_change = recorder.record_environment

    def observe(call: ToolCall, result: ToolResult) -> None:
        """先记录真实观察，再更新任务状态，最后交给可选的界面输出。"""
        recorder.observe_tool(call, result)
        if task.review is not None:
            task.review.observe_tool(call, result)
        if task.fix is not None:
            task.fix.observe_tool(call, result)
        if on_tool_result is not None:
            on_tool_result(call, result)

    def finish(result: RunResult) -> None:
        """仅保存工作工件，数据集标签、隐藏测试和评分完全由外层处理。"""
        try:
            if task.review is not None:
                task.review.finish(result)
            if task.fix is not None:
                task.fix.finish(result)
        except (OSError, ValueError, ToolError):
            result.status = "artifact_error"
            result.error = "任务报告保存失败，请检查工件目录与工作副本。"
        recorder.finish(result)

    runtime = AgentRuntime(
        model,
        tools,
        system_prompt=task.system_prompt,
        config=limits,
        on_tool_result=observe,
        completion_validator=task.review or task.fix,
        on_run_finished=finish,
        on_checkpoint=recorder.checkpoint,
        on_model_event=recorder.observe_model,
        context=context,
    )
    return TaskSession(runtime, workspace, task, environment, settings.task_mode)
