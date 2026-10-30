"""按文件名过滤、分页搜索仓库文本，显式报告扫描限额和跳过文件。"""

import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from repoharness.contracts import ToolDefinition
from repoharness.filesystem import filesystem_path
from repoharness.tools.base import ToolError
from repoharness.tools.workspace import (
    iter_files,
    match_pattern,
    resolve_path,
    validate_pattern,
    validate_workspace,
)

MAX_SEARCH_BYTES = 512000


class SearchTextArgs(BaseModel):
    """约束字面搜索、可选文件模式、大小写规则、翻页位置及扫描预算。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    query: str = Field(min_length=1, max_length=256)
    path: str = Field(default=".", min_length=1, max_length=4096)
    pattern: str = Field(default="*", min_length=1, max_length=256)
    case_sensitive: bool = True
    offset: int = Field(default=0, ge=0, le=10000)
    max_matches: int = Field(default=20, ge=1, le=100)
    max_files: int = Field(default=300, ge=1, le=1000)


class SearchTextTool:
    """搜索字面字符串，返回仓库相对路径、原始行号和匹配附近的代码片段。"""

    def __init__(self, workspace: Path) -> None:
        """固定并校验工作区根目录。"""
        self.workspace = validate_workspace(workspace)

    @property
    def definition(self) -> ToolDefinition:
        """向模型说明字面搜索、文件过滤，以及继续翻页或缩小扫描范围的方式。"""
        return ToolDefinition(
            name="search_text",
            description=(
                "Search literal text, not regex. Filter with pattern, e.g. *.py. "
                "Return paths, line numbers and snippets. Follow next_offset for more "
                "matches; if scan-limited, narrow path/pattern. Skipped files are reported."
            ),
            parameters=SearchTextArgs.model_json_schema(),
        )

    def invoke(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """有界扫描文本；目录内不可读文件计入跳过原因，显式文件读取失败则返回错误。"""
        args = SearchTextArgs.model_validate(arguments)
        path = resolve_path(self.workspace, args.path)
        pattern = validate_pattern(args.pattern)
        # 转义后仍是字面搜索；匹配对象提供原始字符位置，避免 Unicode 折叠导致偏移。
        needle = re.compile(re.escape(args.query), 0 if args.case_sensitive else re.IGNORECASE)
        matches: list[dict[str, Any]] = []
        skipped: dict[str, int] = {}
        scanned = found = 0
        limit_reason: str | None = None
        try:
            for file in iter_files(self.workspace, path):
                relative = file.relative_to(self.workspace).as_posix()
                if not match_pattern(relative, pattern):
                    continue
                if scanned >= args.max_files:
                    limit_reason = "max_files"
                    break
                scanned += 1
                try:
                    with filesystem_path(file).open("rb") as stream:
                        raw = stream.read(MAX_SEARCH_BYTES + 1)
                    if len(raw) > MAX_SEARCH_BYTES:
                        raise ToolError(
                            "file_too_large", "搜索文件超过 512000 字节，请选择较小源码文件。"
                        )
                    if b"\x00" in raw:
                        raise ToolError("not_text_file", "文件包含 NUL 字符，请搜索普通源码文本。")
                    text = raw.decode("utf-8-sig")
                except (OSError, UnicodeError, ToolError) as error:
                    if filesystem_path(path).is_file():
                        raise
                    reason = (
                        error.error_type if isinstance(error, ToolError) else type(error).__name__
                    )
                    skipped[reason] = skipped.get(reason, 0) + 1
                    continue
                for number, line in enumerate(text.splitlines(), 1):
                    match = needle.search(line)
                    if match is None:
                        continue
                    found += 1
                    if found <= args.offset:
                        continue
                    if len(matches) == args.max_matches:
                        limit_reason = "max_matches"
                        break
                    start = max(0, match.start() - 80)
                    matches.append(
                        {"path": relative, "line": number, "text": line[start : start + 500]}
                    )
                if limit_reason == "max_matches":
                    break
        except ToolError as error:
            if error.error_type != "scan_limit":
                raise
            limit_reason = "scan_limit"
        return {
            "matches": matches,
            "scanned_files": scanned,
            "skipped_files": skipped,
            "limit_reached": limit_reason is not None,
            "limit_reason": limit_reason,
            "next_offset": args.offset + len(matches) if limit_reason == "max_matches" else None,
        }


def main() -> None:
    """实例化工具并直接调用一次 invoke，便于逐行 debug。"""
    tool = SearchTextTool(Path("E:\\python_code\\repo_harness"))
    result = tool.invoke(
        {
            "query": "resolve",
            "path": "src/repoharness/tools",
            "pattern": "*.py",
            "case_sensitive": True,
            "max_matches": 100,
        }
    )
    print(result)


if __name__ == "__main__":
    main()
