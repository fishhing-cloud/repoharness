"""分段读取仓库文本，提供可用于下一次调用的续读位置。"""

from pathlib import Path
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from repoharness.contracts import ToolDefinition
from repoharness.filesystem import filesystem_path
from repoharness.tools.base import ToolError
from repoharness.tools.workspace import (
    MAX_READ_BYTES,
    require_file,
    resolve_path,
    validate_workspace,
)


class ReadFileArgs(BaseModel):
    """约束文件路径、从 1 开始的行列位置、可选结束行及输出字符预算。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    file_path: str = Field(min_length=1, max_length=4096)
    start_line: int = Field(default=1, ge=1)
    end_line: int | None = Field(default=None, ge=1)
    start_column: int = Field(default=1, ge=1)
    max_chars: int = Field(default=16000, ge=1, le=32000)
    line_numbers: bool = False

    @model_validator(mode="after")
    def check_range(self) -> Self:
        """拒绝结束行早于起始行的参数组合。"""
        if self.end_line is not None and self.end_line < self.start_line:
            raise ValueError("end_line 不能小于 start_line")
        return self


class ReadFileTool:
    """读取普通 UTF-8 文件，支持行范围、行号和长行续读，不修改文件。"""

    def __init__(self, workspace: Path) -> None:
        """固定并校验工作区根目录。"""
        self.workspace = validate_workspace(workspace)

    @property
    def definition(self) -> ToolDefinition:
        """向模型说明读取范围和续读方式，避免一次读取整个大文件。"""
        return ToolDefinition(
            name="read_file",
            description=(
                "Read a UTF-8 file or inclusive line range; positions are 1-based. "
                "Use line_numbers=true for evidence. If truncated, continue with the "
                "reported next_start_line and next_start_column. Max file size: 2 MiB."
            ),
            parameters=ReadFileArgs.model_json_schema(),
        )

    def invoke(self, arguments: dict[str, Any]) -> str:
        """按预算读取指定位置；失败抛给分发器，截断时明确给出未读位置。"""
        args = ReadFileArgs.model_validate(arguments)
        path = resolve_path(self.workspace, args.file_path)
        require_file(path)
        if filesystem_path(path).stat().st_size > MAX_READ_BYTES:
            raise ToolError("file_too_large", "文件超过 2 MiB；请先缩小目标，选择较小的源码文件。")
        output: list[str] = []
        used = 0
        last_line = 0
        with filesystem_path(path).open("r", encoding="utf-8-sig", newline="") as stream:
            for number, line in enumerate(stream, 1):
                last_line = number
                if number < args.start_line:
                    continue
                if args.end_line is not None and number > args.end_line:
                    break
                if "\x00" in line:
                    raise ToolError("not_text_file", "文件包含 NUL 字符，不能作为源码文本读取。")
                column = args.start_column if number == args.start_line else 1
                if column > len(line) + 1:
                    raise ToolError("invalid_range", "start_column 超出该行长度，请减小列号。")
                text = line[column - 1 :]
                prefix = f"{number}: " if args.line_numbers else ""
                remaining = args.max_chars - used
                if len(prefix) > remaining or (len(prefix) == remaining and text):
                    if not output:
                        raise ToolError(
                            "invalid_arguments", "max_chars 太小，无法容纳行号，请增大预算。"
                        )
                    return "".join(output) + self._continuation(number, column)
                if len(prefix) + len(text) > remaining:
                    taken = remaining - len(prefix)
                    output.append(prefix + text[:taken])
                    return "".join(output) + self._continuation(number, column + taken)
                output.append(prefix + text)
                used += len(prefix) + len(text)
        if last_line == 0 and args.start_column > 1:
            raise ToolError("invalid_range", "空文件只能从第 1 行第 1 列开始读取。")
        if args.start_line > last_line and (last_line > 0 or args.start_line > 1):
            raise ToolError("invalid_range", f"start_line 超出文件范围；文件共有 {last_line} 行。")
        return "".join(output)

    @staticmethod
    def _continuation(line: int, column: int) -> str:
        """生成截断提示，行号和列号指向下一段尚未读取的原始文本。"""
        return f"\n[truncated; next_start_line={line}; next_start_column={column}]"


def main() -> None:
    """实例化工具并直接调用一次 invoke，便于逐行 debug。"""
    tool = ReadFileTool(Path("E:\\python_code\\repo_harness\\src\\repoharness"))
    result = tool.invoke({"path": "app.py", "start_line": 1, "end_line": 100})
    print(result)


if __name__ == "__main__":
    main()
