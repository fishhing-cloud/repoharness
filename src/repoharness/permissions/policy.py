"""集中处理工具入口检查、结果转换，以及 三种模式的任务权限与审计。"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from repoharness.contracts import TaskMode, ToolCall, ToolResult
from repoharness.execution.config import TaskConfig
from repoharness.tools.base import Tool, ToolError
from repoharness.tools.workspace import match_pattern, resolve_path, validate_pattern
from repoharness.workspaces.copy_workspace import TaskWorkspace

READ_TOOLS = {"list_files", "find_files", "read_file", "search_text"}
REVIEW_TOOLS = {"get_review_diff", "read_review_file", "submit_findings"}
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


class ToolPolicy:
    """提供通用前后 Hook；没有任务权限策略时，仍检查调用并统一处理错误。"""

    def before_tool(self, call: ToolCall, tools: Mapping[str, Tool]) -> tuple[Tool, dict[str, Any]]:
        """确认工具存在并解析 JSON 对象，返回可以执行的工具和参数；失败则抛异常。"""
        tool = tools.get(call.name)
        if tool is None:
            raise ToolError(
                "unknown_tool",
                f"未知工具 {call.name}；可选工具：{', '.join(tools)}。",
            )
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
        self, call: ToolCall, *, output: str = "", error: Exception | None = None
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
                output=json.dumps(
                    {"message": "请按工具 schema 修正以下参数后重试。", "issues": issues},
                    ensure_ascii=False,
                ),
            )
        if isinstance(error, ToolError):
            return ToolResult(ok=False, error_type=error.error_type, output=str(error))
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
        """供 before_tool 统一检查任务权限；具体工具只负责参数和实际操作条件。"""
        if self.mode == "normal" and name not in READ_TOOLS:
            raise ToolError("permission_denied", "normal 模式只允许读取和搜索仓库文件。")
        if name in REVIEW_TOOLS:
            if self.mode != "review":
                raise ToolError("permission_denied", "审查专用工具只允许在 Review 模式使用。")
            return  # 路径侧别由绑定固定快照的审查工具检查，不能按 head 根目录解析 base。
        if name not in READ_TOOLS | {"edit_file", "run_tests"}:
            raise ToolError("permission_denied", "任务策略未授权该工具。")
        if name == "run_tests":
            entry = arguments.get("entry")
            if isinstance(entry, str) and entry not in self.config.tests:
                raise ToolError("unknown_test_entry", "只能选择可信配置中声明的测试入口。")
            return
        raw_path = arguments.get("path")
        if name == "edit_file" and self.mode != "fix":
            raise ToolError("permission_denied", "只有 Fix 模式可以编辑，且只能编辑任务副本。")
        if not isinstance(raw_path, str):
            return  # 参数的缺失或类型错误由工具自己的 Pydantic schema 给出反馈。
        path = resolve_path(self.workspace.path, raw_path)
        if name == "edit_file":
            relative = path.relative_to(self.workspace.path).as_posix()
            protected = PROTECTED + self.config.protected_patterns
            if any(
                match_pattern(relative.casefold(), validate_pattern(p).casefold())
                for p in protected
            ):
                raise ToolError("permission_denied", "禁止修改测试和任务配置，请修复生产代码。")
            if not any(
                match_pattern(relative, validate_pattern(p)) for p in self.config.editable_patterns
            ):
                raise ToolError("permission_denied", "该文件不在本任务允许编辑的范围内。")

    def after_tool(
        self, call: ToolCall, *, output: str = "", error: Exception | None = None
    ) -> ToolResult:
        """先统一成功或失败结果，再审计；审计失败保留已有输出并提示核对副本。"""
        result = super().after_tool(call, output=output, error=error)
        try:
            self.workspace.record(
                {
                    "event": "tool_finished",
                    "tool": call.name,
                    "ok": result.ok,
                    "error_type": result.error_type,
                }
            )
        except OSError:
            return ToolResult(
                ok=False,
                error_type="audit_failed",
                output=result.output + "\n审计写入失败；操作可能已经发生，请先核对副本。",
            )
        return result
