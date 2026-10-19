"""按文件名模式定位源码，减少模型逐层猜测目录和重复读取。"""

import json
import os
from pathlib import Path, PurePosixPath
from time import monotonic
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from repoharness.contracts import ToolDefinition
from repoharness.tools.base import ToolError
from repoharness.tools.workspace import (
    iter_files,
    match_pattern,
    resolve_path,
    validate_pattern,
    validate_workspace,
)


class FindFilesArgs(BaseModel):
    """限制查找根目录、文件名模式、匹配翻页起点和返回数量。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    pattern: str = Field(min_length=1, max_length=256)
    path: str = Field(default=".", min_length=1, max_length=4096)
    offset: int = Field(default=0, ge=0, le=10000)
    max_results: int = Field(default=100, ge=1, le=200)


class FindFilesTool:
    """在仓库内查找匹配文件；使用共享遍历边界，不暴露密钥和 Git 内部内容。"""

    def __init__(self, workspace: Path) -> None:
        """固定并校验工作区根目录。"""
        self.workspace = validate_workspace(workspace)

    @property
    def definition(self) -> ToolDefinition:
        """向模型提供按名称定位文件的入口，支持 *.py、**/test_*.py 等模式。"""
        return ToolDefinition(
            name="find_files",
            description=(
                "Find repository files by name/path pattern, e.g. *.py or **/test_*.py. "
                "Does not read contents. Results use stable traversal order. "
                "Follow next_offset; if scan-limited, narrow path."
            ),
            parameters=FindFilesArgs.model_json_schema(),
        )

    def invoke(self, arguments: dict[str, Any]) -> str:
        """分页返回匹配路径，明确区分没有结果、存在下一页和扫描受限。"""
        args = FindFilesArgs.model_validate(arguments)
        path = resolve_path(self.workspace, args.path)
        pattern = validate_pattern(args.pattern)
        files: list[str] = []
        found = scanned = 0
        limit_reason: str | None = None
        try:
            for file in iter_files(self.workspace, path):
                scanned += 1
                relative = file.relative_to(self.workspace).as_posix()
                if not match_pattern(relative, pattern):
                    continue
                found += 1
                if found <= args.offset:
                    continue
                if len(files) == args.max_results:
                    limit_reason = "max_results"
                    break
                files.append(relative)
        except ToolError as error:
            if error.error_type != "scan_limit":
                raise
            limit_reason = "scan_limit"
        return json.dumps(
            {
                "files": files,
                "scanned_files": scanned,
                "limit_reached": limit_reason is not None,
                "limit_reason": limit_reason,
                "next_offset": args.offset + len(files) if limit_reason == "max_results" else None,
            },
            ensure_ascii=False,
        )

def main() -> None:
    """实例化工具并直接调用一次 invoke，便于逐行 debug。"""
    tool = FindFilesTool(Path("E:\\python_code\\repo_harness"))
    result = tool.invoke({"pattern": "*_adapter.py", "path": ".", "offset": 0, "max_results": 100})
    print(result)


if __name__ == "__main__":
    main()
