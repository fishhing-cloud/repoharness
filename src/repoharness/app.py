"""Interactive application: configure once, then talk to one agent session."""

import json
import tempfile
from pathlib import Path

from repoharness.context.conversation import Conversation
from repoharness.contracts import RunResult, RuntimeConfig, ToolCall, ToolResult
from repoharness.execution.config import TaskConfig, load_task_config
from repoharness.fix.session import FixSession
from repoharness.models.model_client import ModelClient
from repoharness.permissions.policy import PermissionPolicy
from repoharness.review.session import ReviewSession
from repoharness.runtime.loop import AgentRuntime
from repoharness.sessions.recorder import SessionRecorder
from repoharness.settings import Settings, load_settings
from repoharness.tasks.setup import configure_task, validate_mode
from repoharness.tools.base import ToolError
from repoharness.tools.registry import ToolRegistry
from repoharness.workspaces.copy_workspace import create_workspace


def show_tool_result(call: ToolCall, result: ToolResult) -> None:
    """显示工具成功或失败及输出预览，完整观察结果仍由 Conversation 保存。"""
    state = "成功" if result.ok else f"失败：{result.error_type}"
    print(f"\n[工具 {call.name}] {state}")
    # 控制台是展示边界；格式化对象不会改变内存中的工具结果。
    output = (
        result.output
        if isinstance(result.output, str)
        else json.dumps(result.output, ensure_ascii=False, indent=2)
    )
    preview = output[:300]
    if len(output) > 300:
        preview += "\n..."
    if preview:
        print(preview)


def build_runtime(settings: Settings) -> AgentRuntime:
    """创建副本并装配任务能力和公共记录器，三种模式共用同一个 AgentRuntime。"""
    validate_mode(settings)  # 创建副本之前显示校验模式
    task_config = (
        TaskConfig()
        if settings.task_mode == "normal"
        else load_task_config(settings.task_config_path)
    )
    workspace = create_workspace(
        settings.workspace, settings.runs_dir or Path(tempfile.gettempdir()) / "repoharness-runs"
    )
    # 返回 tool、prompt、review/fix；不同 mode 的这些值统一放在 task 中。
    task = configure_task(settings, workspace, task_config)
    policy = PermissionPolicy(workspace, settings.task_mode, task_config)
    tools = ToolRegistry(task.tools, policy=policy)
    model = ModelClient(
        api_format=settings.api_format,
        api_key=settings.api_key,
        model=settings.model,
        base_url=settings.base_url,
    )
    config = RuntimeConfig(
        max_rounds=settings.max_rounds,
        max_tool_calls=settings.max_tool_calls,
        max_completion_corrections=settings.max_completion_corrections,
    )
    recorder = SessionRecorder(
        workspace,
        settings.task_mode,
        {
            "task_mode": settings.task_mode,
            "model": settings.model,
            "api_format": settings.api_format,
            "model_client_type": type(model).__name__,
            "runtime": config.model_dump(),
            "tools": [tool.name for tool in tools.definitions()],
            "execution": task_config.model_dump(mode="json")
            if settings.task_mode != "normal"
            else None,
        },
    )

    def observe(call: ToolCall, result: ToolResult) -> None:
        """先保存公共工具记录，再让当前任务接收真实测试结果，最后显示预览。"""
        recorder.observe_tool(call, result)
        if task.review is not None:
            task.review.observe_tool(call, result)
        if task.fix is not None:
            task.fix.observe_tool(call, result)
        show_tool_result(call, result)

    def finish(result: RunResult) -> None:
        """先保存任务报告和补丁，再保存公共结果；工件失败不能标记成功。"""
        if task.review is not None:
            try:
                task.review.finish(result)
            except (OSError, ValueError):
                result.status = "artifact_error"
                result.error = "审查报告保存失败，请检查结果目录。"
        if task.fix is not None:
            try:
                task.fix.finish(result)
            except (OSError, ValueError, ToolError):
                result.status = "artifact_error"
                result.error = "修复补丁或报告保存失败，请检查结果目录与副本。"
        recorder.finish(result)

    return AgentRuntime(
        model,
        tools,
        system_prompt=task.system_prompt,
        config=config,
        on_tool_result=observe,
        completion_validator=task.review or task.fix,
        on_run_finished=finish,
        on_checkpoint=recorder.checkpoint,
    )


def chat(runtime: AgentRuntime) -> int:
    """在当前任务副本上处理多轮输入；clear 只清消息，不清文件,新任务需重新启动。"""
    conversation = Conversation(runtime.system_prompt)
    print("直接输入任务即可。输入 exit 退出，clear 清空当前上下文。")
    while True:
        try:
            prompt = input("\n你 > ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n已退出。")
            return 0
        if not prompt:
            continue
        if prompt.lower() in {"exit", "quit", "q"}:
            print("已退出。")
            return 0
        if prompt.lower() == "clear":
            conversation = Conversation(runtime.system_prompt)
            print("上下文已清空。")
            continue

        print("\nAgent 正在处理...")
        try:
            result = runtime.run(prompt, conversation=conversation)
        except KeyboardInterrupt:
            print("\n本轮已中断。")
            continue
        if result.final_text:
            print(f"\nAgent > {result.final_text}")
        if result.status != "completed":
            print(f"\n[本轮停止：{result.status}]")
            if result.error:
                print(result.error)
            if result.status == "artifact_error":
                return 2  # 记录目录异常时停止会话，避免继续执行无法审计的操作。


def main(project_dir: Path | None = None) -> int:
    """直接运行时加载配置和任务副本，展示实际操作目录后进入交互。"""
    project_dir = (project_dir or Path.cwd()).resolve()
    try:
        settings = load_settings(project_dir)
        # api_key,workspace,model，base_url，max_rounds,max_tool_calls...
        runtime = build_runtime(settings)
        # model,tools,system_prompt,config,on_tool_result...
    except (ValueError, ToolError, OSError) as error:
        print(f"配置提示：{error}")
        return 2
    print(f"RepoHarness | 协议：{settings.api_format} | 模型：{settings.model}")
    print(f"原仓库：{settings.workspace} | 模式：{settings.task_mode}")
    if isinstance(runtime.tools, ToolRegistry) and isinstance(
        runtime.tools.policy, PermissionPolicy
    ):
        print(f"任务副本：{runtime.tools.policy.workspace.path}")
        print(f"结果目录：{runtime.tools.policy.workspace.run_dir}")
        print(f"会话结果：{runtime.tools.policy.workspace.run_dir / 'result.md'}")
    if isinstance(runtime.completion_validator, ReviewSession):
        print(f"固定审查：{runtime.completion_validator.snapshot.specification.title}")
        print(f"审查报告：{runtime.completion_validator.run_dir / 'report.md'}")
    if isinstance(runtime.completion_validator, FixSession):
        print(
            f"修复任务：{runtime.completion_validator.issue.task_id} | "
            f"{runtime.completion_validator.issue.title}"
        )
        print(f"修复报告：{runtime.completion_validator.run_dir / 'report.md'}")
    return chat(runtime)
