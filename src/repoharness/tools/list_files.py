"""分页列出仓库目录，返回稳定顺序和明确的下一页位置。"""

from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from repoharness.contracts import ToolDefinition
from repoharness.filesystem import filesystem_path, normal_path
from repoharness.tools.base import ToolError
from repoharness.tools.workspace import IGNORED_DIRS, private_name, resolve_path, validate_workspace


class ListFilesArgs(BaseModel):
    """限制目录路径、翻页起点和本页条目数。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    path: str = Field(default=".", min_length=1, max_length=4096)
    offset: int = Field(default=0, ge=0, le=10000)
    max_entries: int = Field(default=100, ge=1, le=300)


class ListFilesTool:
    """列出单层目录的可见文件与子目录，隐藏缓存、密钥和越界链接。"""

    def __init__(self, workspace: Path) -> None:
        """固定并校验工作区根目录。"""
        self.workspace = validate_workspace(workspace)

    @property
    def definition(self) -> ToolDefinition:
        """说明目录列表的分页参数和返回游标。"""
        return ToolDefinition(
            name="list_files",
            description="List one directory; use next_offset for another page. Does not recurse.",
            parameters=ListFilesArgs.model_json_schema(),
        )

    def invoke(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """过滤并排序目录条目，只有确实存在下一页时才标记截断。"""
        args = ListFilesArgs.model_validate(arguments)
        directory = resolve_path(self.workspace, args.path)
        if not filesystem_path(directory).exists():
            raise FileNotFoundError
        if not filesystem_path(directory).is_dir():
            raise NotADirectoryError
        candidates = []
        for index, disk_path in enumerate(filesystem_path(directory).iterdir()):
            candidate = normal_path(disk_path)
            if index >= 10000:
                raise ToolError("scan_limit", "单个目录超过 10000 个条目，请选择更小的子目录。")
            if candidate.name.casefold() in IGNORED_DIRS or private_name(candidate.name):
                continue
            try:
                resolved = resolve_path(self.workspace, str(candidate))
            except (PermissionError, OSError):
                continue
            if not filesystem_path(resolved).exists():
                continue
            candidates.append(
                {
                    "path": candidate.relative_to(self.workspace).as_posix(),
                    "type": "directory" if filesystem_path(resolved).is_dir() else "file",
                }
            )
        candidates.sort(key=lambda entry: entry["path"])
        entries = candidates[args.offset : args.offset + args.max_entries]
        more = args.offset + len(entries) < len(candidates)
        return {
            "entries": entries,
            "limit_reached": more,
            "next_offset": args.offset + len(entries) if more else None,
        }


def main() -> None:
    """实例化工具并直接调用一次 invoke，便于逐行 debug。"""
    tool = ListFilesTool(Path("E:\\python_code\\repo_harness\\src\\repoharness"))
    result = tool.invoke({"path": ".", "offset": 0, "max_entries": 100})
    print(result)


if __name__ == "__main__":
    main()
