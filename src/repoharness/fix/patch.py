"""以初始副本为基准生成统一补丁，不调用 Git，也不依赖运行中可能变化的源文件。"""

import difflib
import hashlib
import json
from dataclasses import dataclass
from typing import Any

from repoharness.execution.config import TaskConfig
from repoharness.filesystem import filesystem_path
from repoharness.permissions.policy import check_editable_path
from repoharness.tools.base import ToolError
from repoharness.tools.workspace import resolve_path
from repoharness.workspaces.copy_workspace import TaskWorkspace, file_manifest, manifest_version


def unified_patch(path: str, before: bytes | None, after: bytes | None) -> str:
    """生成 UTF-8 unified diff，保留 CRLF 和缺少末尾换行的标记，支持空格文件名。"""

    def label(prefix: str, content: bytes | None) -> str:
        """为不存在的一侧使用 /dev/null，特殊文件名按补丁格式引用。"""
        if content is None:
            return "/dev/null"
        name = prefix + path
        return (
            json.dumps(name, ensure_ascii=False)
            if any(c.isspace() or c == '"' for c in name)
            else name
        )

    lines = difflib.unified_diff(
        (before or b"").decode("utf-8").splitlines(keepends=True),
        (after or b"").decode("utf-8").splitlines(keepends=True),
        fromfile=label("a/", before),
        tofile=label("b/", after),
    )
    return "".join(
        line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in lines
    )


@dataclass(frozen=True)
class PatchState:
    """一次读取的补丁及版本；元数据和正文分开，避免把长 diff 嵌套成 JSON 字符串。"""

    base_version: str
    workspace_version: str
    files: list[dict[str, Any]]
    diffs: dict[str, str]
    violations: list[str]

    @property
    def text(self) -> str:
        """按路径稳定拼接完整补丁，正文单独保存为 patch.diff。"""
        return "".join(self.diffs.values())


class PatchSnapshot:
    """在内存冻结初始文件字节，之后只读取副本；当前仓库上限沿用 100 MiB。"""

    def __init__(self, workspace: TaskWorkspace, config: TaskConfig) -> None:
        """在任何 Agent 编辑前捕获基准，内容哈希必须对应创建副本时的 manifest。"""
        self.workspace = workspace
        self.config = config
        self.manifest = dict(workspace.source_manifest)
        self.base_version = manifest_version(self.manifest)
        self.originals = {
            name: filesystem_path(resolve_path(workspace.path, name)).read_bytes()
            for name in self.manifest
        }
        if (
            any(
                hashlib.sha256(data).hexdigest() != self.manifest[name]
                for name, data in self.originals.items()
            )
            or workspace.version() != self.base_version
        ):
            raise ToolError("workspace_changed", "修复基准初始化期间副本发生变化，请重启任务。")

    def build(self) -> PatchState:
        """比较完整 manifest，拒绝越界改动；导出文本变更供报告使用，不应用到原目录。"""
        current = file_manifest(self.workspace.path)
        version = manifest_version(current)
        files: list[dict[str, Any]] = []
        diffs: dict[str, str] = {}
        violations: list[str] = []
        for name in sorted(self.manifest.keys() | current.keys()):
            if self.manifest.get(name) == current.get(name):
                continue
            before = self.originals.get(name)
            after = (
                filesystem_path(resolve_path(self.workspace.path, name)).read_bytes()
                if name in current
                else None
            )
            if after is not None and hashlib.sha256(after).hexdigest() != current[name]:
                raise ToolError("workspace_changed", "生成补丁期间文件变化，请重新读取当前 diff。")
            files.append(
                {
                    "path": name,
                    "kind": "added"
                    if before is None
                    else "deleted"
                    if after is None
                    else "modified",
                    "before_sha256": self.manifest.get(name),
                    "after_sha256": current.get(name),
                }
            )
            try:
                check_editable_path(name, self.config)
            except ToolError as error:
                violations.append(f"{name}：{error}")
            if before is None or after is None:
                violations.append(f"{name}：当前工具仅支持修改已有文件，不接受新增或删除文件。")
            if any(char in name for char in ("\n", "\r", "\t")):
                violations.append(f"{name!r}：文件名含控制字符，不能安全导出补丁。")
                continue
            try:
                if b"\x00" in (before or b"") or b"\x00" in (after or b""):
                    raise ValueError("binary file")
                diffs[name] = unified_patch(name, before, after)
            except (UnicodeError, ValueError):
                violations.append(f"{name}：非 UTF-8 文本，本版不能导出二进制补丁。")
        if self.workspace.version() != version:
            raise ToolError("workspace_changed", "生成补丁期间副本发生变化，请重试。")
        return PatchState(self.base_version, version, files, diffs, violations)
