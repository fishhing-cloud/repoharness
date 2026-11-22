"""Interactive application: configure once, then talk to one agent session."""

import json
from pathlib import Path

from repoharness.context.conversation import Conversation
from repoharness.contracts import ToolCall, ToolResult
from repoharness.environments.schemas import EnvironmentError
from repoharness.fix.session import FixSession
from repoharness.permissions.policy import PermissionPolicy, RepositoryPreparationPolicy
from repoharness.review.session import ReviewSession
from repoharness.runtime.loop import AgentRuntime
from repoharness.settings import Settings, load_settings
from repoharness.tasks.runner import build_task_session
from repoharness.tools.base import ToolError
from repoharness.tools.registry import ToolRegistry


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
    """日常入口委托公共任务工厂，不装配数据集和评测器。"""
    return build_task_session(
        settings,
        on_tool_result=show_tool_result,
    ).runtime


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
    except (ValueError, ToolError, OSError, EnvironmentError) as error:
        print(f"配置提示：{error}")
        return 2
    print(f"RepoHarness | 协议：{settings.api_format} | 模型：{settings.model}")
    source = settings.github.target.url if settings.github else settings.workspace
    print(f"任务来源：{source} | 模式：{settings.task_mode}")
    if isinstance(runtime.tools, ToolRegistry) and isinstance(
        runtime.tools.policy, (PermissionPolicy, RepositoryPreparationPolicy)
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
    try:
        return chat(runtime)
    finally:
        if isinstance(runtime.tools, ToolRegistry):
            runtime.tools.close()
