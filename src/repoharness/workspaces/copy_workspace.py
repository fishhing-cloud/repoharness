"""创建与源仓库没有硬链接的任务副本，并保存文件版本和来源记录。"""

import json
import os
import shutil
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from uuid import uuid4

from repoharness.filesystem import filesystem_path as _filesystem_path
from repoharness.filesystem import normal_path
from repoharness.repositories.git import read_blob_ids
from repoharness.tools.base import ToolError
from repoharness.tools.workspace import IGNORED_DIRS, private_name, validate_workspace
from repoharness.workspaces.git_versions import GitSnapshot, GitVersions

EXCLUDED = IGNORED_DIRS | {".repoharness", ".ssh", ".aws", ".codex"}
MAX_COPY_FILES = 5000
MAX_COPY_BYTES = 100 * 1024 * 1024
MAX_COPY_ENTRIES = 20000


def _scan_failure(error: OSError) -> None:
    """源目录不可访问时停止创建副本，不能把未扫描到的内容当成空仓库。"""
    raise ToolError(
        "workspace_unreadable", "源仓库存在不可访问的目录，请先确认读取权限。"
    ) from error


def build_blob_manifest(root: Path) -> dict[str, str]:
    """安全筛选普通文件并由 Git 批量计算 blob ID；不再计算 SHA-256 文件指纹。"""
    root = _filesystem_path(root)
    files: dict[str, Path] = {}
    total = visited = 0
    for directory, subdirs, names in os.walk(root, followlinks=False, onerror=_scan_failure):
        visited += len(subdirs) + len(names) + 1
        if visited > MAX_COPY_ENTRIES:
            raise ToolError("workspace_too_large", "源目录条目过多，请缩小目标仓库。")
        subdirs[:] = sorted(
            name
            for name in subdirs
            if name.casefold() not in EXCLUDED
            and not private_name(name)
            and not (Path(directory) / name).is_symlink()
            and not (Path(directory) / name).is_junction()
        )
        for name in sorted(names):
            path = Path(directory) / name
            if private_name(name) or path.is_symlink() or not path.is_file():
                continue
            total += path.stat().st_size
            if len(files) >= MAX_COPY_FILES or total > MAX_COPY_BYTES:
                raise ToolError(
                    "workspace_too_large", "任务副本超过 5000 文件或 100 MiB，请缩小目标仓库。"
                )
            files[path.relative_to(root).as_posix()] = normal_path(path)
    return dict(zip(files, read_blob_ids(list(files.values())), strict=True))


@dataclass(frozen=True)
class TaskWorkspace:
    """区分原仓库、模型可见副本和仅宿主可访问的运行工件目录。"""

    source: Path
    path: Path
    run_dir: Path
    source_manifest: dict[str, str]

    @cached_property
    def versions(self) -> GitVersions:
        """同一工作区复用内存缓存，Git 对象库位于工作区之外的任务工件中。"""
        return GitVersions(self.run_dir / "git-versions")

    def snapshot(self, manifest: dict[str, str] | None = None) -> GitSnapshot:
        """将当前代码存为 Git 树，并核对生成期间文件未变化，拒绝混合版本。"""
        before = build_blob_manifest(self.path) if manifest is None else manifest
        try:
            snapshot = self.versions.snapshot(self.path, before)
            if build_blob_manifest(self.path) != before:
                raise ToolError("workspace_changed", "生成 Git 代码版本期间文件发生变化，请重试。")
        except (ToolError, OSError):
            self.versions.invalidate()
            raise
        self.versions.register(snapshot.tree)
        return snapshot

    def version(self) -> str:
        """返回当前代码的 Git tree ID；编辑改变树，HEAD 和 .git 改动不会冒充代码版本。"""
        return self.snapshot().tree

    def original_unchanged(self) -> bool:
        """比较源仓库的任务文件哈希；实际编辑工具从不接收源路径作为写入根目录。"""
        return build_blob_manifest(self.source) == self.source_manifest

    def record(self, event: Mapping[str, object]) -> None:
        """只负责把完整事件追加到文件，事件字段由记录器组装。"""
        with (self.run_dir / "events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event, ensure_ascii=False) + "\n")


def create_workspace(source: Path, runs_dir: Path) -> TaskWorkspace:
    """复制源仓库的可用文件并验证哈希；运行目录必须位于源仓库之外。"""
    source = validate_workspace(source)
    runs_dir = runs_dir.resolve()
    if runs_dir == source or runs_dir.is_relative_to(source):
        raise ValueError("运行目录必须位于目标仓库之外，避免改变原目录或递归复制自身。")
    original = build_blob_manifest(source)
    run_dir = runs_dir / uuid4().hex
    work = run_dir / "workspace"
    _filesystem_path(work).mkdir(parents=True, exist_ok=False)
    for relative in original:
        origin = _filesystem_path(source / relative)
        # 每次复制前重查链接，防止把链接目标误当作任务文件。
        if origin.is_symlink() or not origin.resolve().is_relative_to(_filesystem_path(source)):
            raise ToolError("workspace_changed", "源仓库在复制期间变化，请重新创建任务。")
        target = _filesystem_path(work / relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(origin, target, follow_symlinks=False)
    if build_blob_manifest(work) != original or build_blob_manifest(source) != original:
        raise ToolError("workspace_changed", "源仓库在复制期间变化，副本未通过一致性检查。")
    task = TaskWorkspace(source, work, run_dir, original)
    snapshot = task.snapshot()
    _filesystem_path(run_dir / "manifest.json").write_text(
        json.dumps(
            {
                "source": str(source),
                "workspace": str(work),
                "files": original,
                "files_integrity_algorithm": "git_blob",
                "version": snapshot.tree,
                "version_kind": "git_tree",
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return task


if __name__ == "__main__":
    create_workspace(
        Path("E:\\python_code\\learn_git"), Path("E:\\python_code\\repo_harness\\repoharness-runs")
    )
