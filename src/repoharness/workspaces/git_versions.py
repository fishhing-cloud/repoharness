"""用 Git blob/tree 保存任务代码版本，不写用户索引、分支或提交。"""

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from repoharness.filesystem import filesystem_path
from repoharness.integrations.github.schemas import commit_sha
from repoharness.repositories.git import GitRepository
from repoharness.sessions.artifacts import write_json
from repoharness.tools.base import ToolError


@dataclass(frozen=True)
class GitSnapshot:
    """tree 标识整份代码，blobs 标识各文件原始字节，二者都是真实 Git 对象。"""

    tree: str
    blobs: dict[str, str]


class GitVersions:
    """每个任务独立的对象库；原始、编辑后和测试版本使用同一种 Git tree ID。"""

    def __init__(self, directory: Path) -> None:
        """对象库放在运行工件目录，普通文件工具及测试容器均不接触它。"""
        self.location_file = directory.parent / "git-versions.json"
        directory = directory.resolve()
        if os.name == "nt" and len(str(directory)) > 200:
            # Git for Windows 的仓库 cwd 有长度限制；对象库存到同一运行树的较短上层位置。
            # 代码仍留在原副本；位置记录随任务保存，不改变版本 ID。
            parent = next(path for path in directory.parents if len(str(path)) <= 150)
            directory = parent / ".repoharness-git" / uuid5(NAMESPACE_URL, str(directory)).hex
        self.git = GitRepository(directory)
        self.ready = False
        self.blobs: set[str] = set()
        self.trees: dict[bytes, str] = {}
        self._last_manifest: dict[str, str] | None = None
        self._last_snapshot: GitSnapshot | None = None

    def registered(self) -> set[str]:
        """只读取本任务确认过的完整代码树；对象库内的子树或 blob 不自动获得比较权限。"""
        if not filesystem_path(self.location_file).is_file():
            return set()
        data = json.loads(filesystem_path(self.location_file).read_text(encoding="utf-8"))
        if data.get("object_store") != str(self.git.root):
            raise ToolError("invalid_version_store", "版本登记与当前任务对象库不一致。")
        return {commit_sha(value) for value in data.get("registered_versions", [])}

    def register(self, tree: str) -> None:
        """完整性核验通过后登记版本，保留同一任务其他工作区已登记的根树。"""
        self._initialize()
        versions = self.registered()
        if tree not in versions:
            versions.add(commit_sha(tree))
            write_json(
                filesystem_path(self.location_file),
                {
                    "version_kind": "git_tree",
                    "object_store": str(self.git.root),
                    "registered_versions": sorted(versions),
                },
            )

    def import_version(self, other: "GitVersions", tree: str) -> None:
        """仅导入当前 Review 绑定的另一侧已登记树，跨对象库比较不开放任意仓库路径。"""
        if tree not in other.registered():
            raise ToolError("unknown_version", "版本没有在本任务登记。")
        self._initialize()
        if tree not in self.registered():
            pack = other.git.run("pack-objects", "--stdout", "--revs", stdin=(tree + "\n").encode())
            self.git.run("unpack-objects", "-q", stdin=pack)
            self.register(tree)

    def _initialize(self) -> None:
        """首次需要版本才初始化空对象库，清空模板，固定使用 SHA-1 Git 对象格式。"""
        if not self.ready:
            filesystem_path(self.git.root).mkdir(parents=True, exist_ok=True)
            self.git.run("init", "--object-format=sha1", "--template=", "--quiet")
            if not filesystem_path(self.location_file).is_file():
                write_json(
                    filesystem_path(self.location_file),
                    {
                        "version_kind": "git_tree",
                        "object_store": str(self.git.root),
                    },
                )
            self.ready = True

    def blob(self, content: bytes) -> str:
        """由 Git 写入原始字节并返回 blob ID，缓存只记录已保存的 Git 对象。"""
        self._initialize()
        identifier = commit_sha(
            self.git.run("hash-object", "-w", "--no-filters", "--stdin", stdin=content)
            .decode()
            .strip()
        )
        self.blobs.add(identifier)
        return identifier

    def invalidate(self) -> None:
        """版本生成期间文件变化时丢弃推测状态，下一次按真实 Git blob 清单重试。"""
        self.blobs.clear()
        self._last_manifest = None
        self._last_snapshot = None

    def snapshot(self, root: Path, manifest: dict[str, str]) -> GitSnapshot:
        """批量写入新 blob，递归生成 tree；未变内容复用对象，不执行 add 或 commit。"""
        self._initialize()
        if manifest == self._last_manifest and self._last_snapshot is not None:
            return self._last_snapshot
        pending: dict[str, Path] = {}
        for name, identifier in manifest.items():
            path = root / name
            if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
                raise ToolError("workspace_changed", "生成 Git 版本时发现路径越界或链接。")
            if identifier not in self.blobs:
                pending[identifier] = path
        if pending:
            identifiers = self.git.hash_files(list(pending.values()), write=True)
            # 清单读取与对象写入都由 Git 标识，竞争写入无需另一套 SHA-256 才能识别。
            if identifiers != list(pending):
                raise ToolError("workspace_changed", "Git 读取期间文件字节发生变化，请重试。")
            self.blobs.update(identifiers)
        files = dict(manifest)
        directories: dict[str, Any] = {}
        for name, identifier in files.items():
            node = directories
            parts = name.split("/")
            for part in parts[:-1]:
                node = node.setdefault(part, {})
            node[parts[-1]] = identifier
        snapshot = GitSnapshot(self._tree(directories), files)
        self._last_manifest, self._last_snapshot = dict(manifest), snapshot
        return snapshot

    def _tree(self, entries: dict[str, Any]) -> str:
        """由 mktree 排序并写入标准树对象，文件采用普通代码文件模式，不记录宿主权限。"""
        rows = []
        for name, value in entries.items():
            directory = isinstance(value, dict)
            identifier = self._tree(value) if directory else value
            mode, kind = ("040000", "tree") if directory else ("100644", "blob")
            rows.append(f"{mode} {kind} {identifier}\t{name}\0".encode("utf-8"))
        data = b"".join(rows)
        if data not in self.trees:
            self.trees[data] = commit_sha(self.git.run("mktree", "-z", stdin=data).decode().strip())
        return self.trees[data]
