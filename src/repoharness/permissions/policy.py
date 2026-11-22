"""集中处理工具入口检查、结果转换和三种模式的任务权限；运行事件由记录器保存。"""

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from repoharness.contracts import TaskMode, ToolCall, ToolOutput, ToolResult
from repoharness.execution.config import TaskConfig
from repoharness.execution.selection import TestSelection, validate_targets
from repoharness.tools.base import Tool, ToolError
from repoharness.tools.workspace import match_pattern, resolve_path, validate_pattern
from repoharness.workspaces.copy_workspace import TaskWorkspace

# task_state 只维护模型笔记，不能修改仓库文件或提升工具权限。
READ_TOOLS = {
    "list_files",
    "find_files",
    "read_file",
    "search_text",
    "read_tool_result",
    "task_state",
}
REVIEW_TOOLS = {"read_review_file", "submit_findings"}
FIX_TOOLS = {"submit_fix"}
PROTECTED = (
    "tests/*",
    "**/tests/*",
    "test_*.py",
    "**/test_*.py",
    "*_test.py",
    "**/*_test.py",
    "conftest.py",
    "**/conftest.py",
    "task-config*.json",
    "**/task-config*.json",
)


def check_editable_path(relative: str, config: TaskConfig) -> None:
    """共享编辑范围规则，供工具前置授权和最终补丁检查使用，避免两套范围不一致。"""
    protected = PROTECTED + config.protected_patterns
    if any(match_pattern(relative.casefold(), validate_pattern(p).casefold()) for p in protected):
        raise ToolError("permission_denied", "禁止修改测试和任务配置，请修复生产代码。")
    if not any(match_pattern(relative, validate_pattern(p)) for p in config.editable_patterns):
        raise ToolError("permission_denied", "该文件不在本任务允许编辑的范围内。")


class ToolPolicy:
    """提供通用前后 Hook；没有任务权限策略时，仍检查调用并统一处理错误。"""

    def before_tool(self, call: ToolCall, tools: Mapping[str, Tool]) -> tuple[Tool, dict[str, Any]]:
        """确认工具存在且模式绑定一致，解析 JSON 对象后返回可执行工具和参数。"""
        tool = tools.get(call.name)
        if tool is None:
            raise ToolError(
                "unknown_tool",
                f"未知工具 {call.name}；可选工具：{', '.join(tools)}。",
            )
        bound_mode = getattr(tool, "task_mode", None)
        if bound_mode is not None and bound_mode != getattr(self, "mode", bound_mode):
            raise ToolError("permission_denied", "工具绑定的模式与当前任务不一致。")
        try:
            if len(call.arguments) > 64000:
                raise ValueError
            arguments = json.loads(call.arguments)
        except (ValueError, TypeError, RecursionError):
            raise ToolError(
                "invalid_arguments",
                "参数必须是长度不超过 64000 字符的合法 JSON 对象，请检查引号和括号。",
            ) from None
        if not isinstance(arguments, dict):
            raise ToolError("invalid_arguments", "参数必须是 JSON 对象，不能是数组或 null。")
        return tool, arguments

    def after_tool(
        self, call: ToolCall, *, output: ToolOutput = "", error: Exception | None = None
    ) -> ToolResult:
        """把正常输出或异常统一为 ToolResult；不回显原始参数值和未知异常详情。"""
        if error is None:
            return ToolResult(ok=True, output=output)
        if isinstance(error, ValidationError):
            issues = [
                {
                    "field": ".".join(str(part) for part in issue["loc"]) or "(root)",
                    "type": issue["type"],
                    "message": issue["msg"],
                }
                for issue in error.errors(include_input=False, include_context=False)[:8]
            ]
            return ToolResult(
                ok=False,
                error_type="invalid_arguments",
                output={"message": "请按工具 schema 修正以下参数后重试。", "issues": issues},
            )
        if isinstance(error, ToolError):
            return ToolResult(ok=False, error_type=error.error_type, output=error.output)
        if isinstance(error, FileNotFoundError):
            error_type = "file_not_found"
            message = "路径不存在。先用 list_files 或 find_files 确认文件名，再重试。"
        elif isinstance(error, IsADirectoryError):
            error_type = "is_directory"
            message = "该路径是目录；请用 list_files 查看目录，或指定一个文件。"
        elif isinstance(error, NotADirectoryError):
            error_type = "not_directory"
            message = "该路径不是目录；读取文件请使用 read_file。"
        elif isinstance(error, PermissionError):
            error_type = "permission_denied"
            message = "路径越界、属于受保护配置，或没有访问权限。请使用仓库内普通文件。"
        elif isinstance(error, UnicodeError):
            error_type = "not_text_file"
            message = "文件不是有效的 UTF-8 文本；请选择代码文本文件。"
        elif isinstance(error, OSError):
            error_type = "io_error"
            message = "文件系统操作失败，请确认路径有效、文件可访问后重试。"
        else:
            error_type = "execution_error"
            message = f"工具执行异常（{type(error).__name__}），请调整调用或换用其他工具。"
        return ToolResult(ok=False, error_type=error_type, output=message)


@dataclass(frozen=True)
class PermissionPolicy(ToolPolicy):
    """扩展通用 Hook：只授权任务副本，保护测试和配置，普通模式只读。"""

    workspace: TaskWorkspace
    mode: TaskMode
    config: TaskConfig

    def before_tool(self, call: ToolCall, tools: Mapping[str, Tool]) -> tuple[Tool, dict[str, Any]]:
        """先检查工具和 JSON，再检查任务权限；通过后才允许 Registry 调用 invoke。"""
        tool, arguments = super().before_tool(call, tools)
        self.check_permission(call.name, arguments)
        return tool, arguments

    def check_permission(self, name: str, arguments: dict[str, Any]) -> None:
        """供 before_tool 统一检查任务权限；具体工具只负责参数和实际操作条件。
        防止越出任务工作区、访问受保护路径的安全检查"""
        if self.mode == "normal" and name not in READ_TOOLS:
            raise ToolError("permission_denied", "normal 模式只允许读取和搜索仓库文件。")
        if name in REVIEW_TOOLS:
            if self.mode != "review":
                raise ToolError("permission_denied", "审查专用工具只允许在 Review 模式使用。")
            return  # 路径侧别由绑定固定快照的审查工具检查，不能按 head 根目录解析 base。
        if name in FIX_TOOLS:
            if self.mode != "fix":
                raise ToolError("permission_denied", "修复专用工具只允许在 Fix 模式使用。")
            return
        if name == "git_diff" and self.mode in {"fix", "review"}:
            return  # 仓库及比较版本由工具绑定，不能传入任意 Git 命令或 ref。
        if name not in READ_TOOLS | {"edit_file", "run_tests"}:
            raise ToolError("permission_denied", "任务策略未授权该工具。")
        if name == "run_tests":
            selection = TestSelection.model_validate(arguments)
            validate_targets(self.workspace.path, selection.targets)
            return
        raw_path = arguments.get("path")
        if name == "edit_file" and self.mode != "fix":
            raise ToolError("permission_denied", "只有 Fix 模式可以编辑，且只能编辑任务副本。")
        if not isinstance(raw_path, str):
            return  # 参数的缺失或类型错误由工具自己的 Pydantic schema 给出反馈。
        path = resolve_path(self.workspace.path, raw_path)
        if name == "edit_file":
            relative = path.relative_to(self.workspace.path).as_posix()
            check_editable_path(relative, self.config)


@dataclass(frozen=True)
class RepositoryPreparationPolicy(ToolPolicy):
    """GitHub 启动阶段只允许读取任务和准备仓库；就绪后复用原任务权限。"""

    workspace: TaskWorkspace
    mode: TaskMode
    ready: Callable[[], bool]
    configuration: Callable[[], TaskConfig]
    metadata_tool: str

    def before_tool(self, call: ToolCall, tools: Mapping[str, Tool]) -> tuple[Tool, dict[str, Any]]:
        """所有工具权限只在此前置 Hook 检查，不让 invoke 重复检查策略。"""
        tool, arguments = super().before_tool(call, tools)
        if call.name in {self.metadata_tool, "prepare_repository"}:
            return tool, arguments
        if not self.ready():
            raise ToolError(
                "repository_not_prepared", "请先读取 GitHub 任务并调用 prepare_repository。"
            )
        PermissionPolicy(self.workspace, self.mode, self.configuration()).check_permission(
            call.name, arguments
        )
        return tool, arguments
