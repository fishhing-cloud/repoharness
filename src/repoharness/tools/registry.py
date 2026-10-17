"""注册固定工具集合，将参数错误与执行失败转换成模型可以纠正的观察结果。"""

import json
from typing import Iterable

from pydantic import ValidationError

from repoharness.contracts import ToolCall, ToolDefinition, ToolResult
from repoharness.tools.base import Tool, ToolError


class ToolRegistry:
    """统一保存工具与 schema 快照；单次工具失败不会中断 Agent 主循环。"""

    def __init__(self, tools: Iterable[Tool] = ()) -> None:
        """依次注册工具，工具参数 schema 只在注册时生成。"""
        self._tools: dict[str, Tool] = {}
        self._definitions: list[ToolDefinition] = []
        for tool in tools:
            self.register(tool)

    def register(self, tool: Tool) -> None:
        """保存工具和定义的独立快照，拒绝同名工具覆盖已有实现。"""
        definition = tool.definition.model_copy(deep=True)
        name = definition.name
        if name in self._tools:
            raise ValueError(f"Duplicate tool registration: {name}")
        self._tools[name] = tool
        self._definitions.append(definition)

    def definitions(self) -> list[ToolDefinition]:
        """返回 schema 副本，避免模型适配器或调用者意外改动注册表。"""
        return [definition.model_copy(deep=True) for definition in self._definitions]

    def execute(self, call: ToolCall) -> ToolResult:
        """解析 JSON、执行工具并分类失败；反馈中不包含原始参数值或异常堆栈。"""
        tool = self._tools.get(call.name)
        if tool is None:
            return ToolResult(
                ok=False,
                error_type="unknown_tool",
                output=f"未知工具 {call.name}；可选工具：{', '.join(self._tools)}。",
            )
        try:
            if len(call.arguments) > 64000:
                raise ValueError
            arguments = json.loads(call.arguments)
        except (ValueError, TypeError, RecursionError):
            return ToolResult(
                ok=False,
                error_type="invalid_arguments",
                output="参数必须是长度不超过 64000 字符的合法 JSON 对象，请检查引号和括号。",
            )
        if not isinstance(arguments, dict):
            return ToolResult(
                ok=False,
                error_type="invalid_arguments",
                output="参数必须是 JSON 对象，不能是数组或 null。",
            )
        try:
            return ToolResult(ok=True, output=tool.invoke(arguments))
        except ValidationError as error:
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
        except ToolError as error:
            return ToolResult(ok=False, error_type=error.error_type, output=str(error))
        except FileNotFoundError:
            return ToolResult(
                ok=False,
                error_type="file_not_found",
                output="路径不存在。先用 list_files 或 find_files 确认文件名，再重试。",
            )
        except IsADirectoryError:
            return ToolResult(
                ok=False,
                error_type="is_directory",
                output="该路径是目录；请用 list_files 查看目录，或指定一个文件。",
            )
        except NotADirectoryError:
            return ToolResult(
                ok=False,
                error_type="not_directory",
                output="该路径不是目录；读取文件请使用 read_file。",
            )
        except PermissionError:
            return ToolResult(
                ok=False,
                error_type="permission_denied",
                output="路径越界、属于受保护配置，或没有访问权限。请使用仓库内普通文件。",
            )
        except UnicodeError:
            return ToolResult(
                ok=False,
                error_type="not_text_file",
                output="文件不是有效的 UTF-8 文本；请选择代码文本文件。",
            )
        except OSError:
            return ToolResult(
                ok=False,
                error_type="io_error",
                output="文件系统操作失败，请确认路径有效、文件可访问后重试。",
            )
        except Exception as error:
            return ToolResult(
                ok=False,
                error_type="execution_error",
                output=f"工具执行异常（{type(error).__name__}），请调整调用或换用其他工具。",
            )
