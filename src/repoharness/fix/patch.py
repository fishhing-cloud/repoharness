"""用 Git 比较固定初始 tree 与当前 tree，统一生成本地和 GitHub Fix 补丁。"""

from dataclasses import dataclass
from typing import Any

from repoharness.execution.config import TaskConfig
from repoharness.filesystem import filesystem_path
from repoharness.permissions.policy import check_editable_path
from repoharness.tools.base import ToolError
from repoharness.tools.workspace import resolve_path
from repoharness.workspaces.copy_workspace import TaskWorkspace, build_blob_manifest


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
    """冻结初始 Git tree；补丁始终比较代码快照，远端 commit 仅记录来源。"""

    def __init__(
        self,
        workspace: TaskWorkspace,
        config: TaskConfig,
        *,
        base_commit: str | None = None,
    ) -> None:
        """在任何 Agent 编辑前冻结 Git 基准，blob 清单必须对应副本创建时的清单。"""
        self.workspace = workspace
        self.config = config
        self.base_commit = base_commit
        self.manifest = dict(workspace.source_manifest)
        initial = workspace.snapshot()
        self.base_version = initial.tree
        self.base_blobs = initial.blobs
        if initial.blobs != self.manifest:
            raise ToolError("workspace_changed", "修复基准初始化期间副本发生变化，请重启任务。")

    def build(self) -> PatchState:
        """比较完整 manifest，拒绝越界改动；导出文本变更供报告使用，不应用到原目录。"""
        current = build_blob_manifest(self.workspace.path)
        snapshot = self.workspace.snapshot(current)
        version = snapshot.tree
        files: list[dict[str, Any]] = []
        diffs: dict[str, str] = {}
        violations: list[str] = []
        for name in sorted(self.manifest.keys() | current.keys()):
            if self.manifest.get(name) == current.get(name):
                continue
            before = (
                self.workspace.versions.git.blob(self.base_version, name)
                if name in self.manifest
                else None
            )
            after = (
                filesystem_path(resolve_path(self.workspace.path, name)).read_bytes()
                if name in current
                else None
            )
            if after is not None and self.workspace.versions.blob(after) != current[name]:
                raise ToolError("workspace_changed", "生成补丁期间文件变化，请重新读取当前 diff。")
            files.append(
                {
                    "path": name,
                    "kind": "added"
                    if before is None
                    else "deleted"
                    if after is None
                    else "modified",
                    "before_blob": self.base_blobs.get(name),
                    "after_blob": snapshot.blobs.get(name),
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
                (before or b"").decode("utf-8")
                (after or b"").decode("utf-8")
                diffs[name] = self.workspace.versions.git.diff(
                    self.base_version, version, path=name
                )
            except (UnicodeError, ValueError):
                violations.append(f"{name}：非 UTF-8 文本，本版不能导出二进制补丁。")
        if self.workspace.version() != version:
            raise ToolError("workspace_changed", "生成补丁期间副本发生变化，请重试。")
        return PatchState(self.base_version, version, files, diffs, violations)
