"""创建与源仓库没有硬链接的任务副本，并保存文件版本和来源记录。"""

import hashlib
import json
import os
import shutil
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from repoharness.filesystem import filesystem_path as _filesystem_path
from repoharness.tools.base import ToolError
from repoharness.tools.workspace import IGNORED_DIRS, private_name, validate_workspace

EXCLUDED = IGNORED_DIRS | {".repoharness", ".ssh", ".aws", ".codex"}
MAX_COPY_FILES = 5000
MAX_COPY_BYTES = 100 * 1024 * 1024
MAX_COPY_ENTRIES = 20000


def _scan_failure(error: OSError) -> None:
    """源目录不可访问时停止创建副本，不能把未扫描到的内容当成空仓库。"""
    raise ToolError(
        "workspace_unreadable", "源仓库存在不可访问的目录，请先确认读取权限。"
    ) from error


def file_manifest(root: Path) -> dict[str, str]:
    """哈希可进入任务的普通文件；拒绝复制链接、设备、秘密配置和缓存。"""
    root = _filesystem_path(root)
    result: dict[str, str] = {}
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
            if len(result) >= MAX_COPY_FILES or total > MAX_COPY_BYTES:
                raise ToolError(
                    "workspace_too_large", "任务副本超过 5000 文件或 100 MiB，请缩小目标仓库。"
                )
            with path.open("rb") as stream:
                result[path.relative_to(root).as_posix()] = hashlib.file_digest(
                    stream, "sha256"
                ).hexdigest()
    return result


def manifest_version(manifest: dict[str, str]) -> str:
    """把文件路径和内容哈希合成一个版本，用于绑定补丁和测试结果。"""
    data = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class TaskWorkspace:
    """区分原仓库、模型可见副本和仅宿主可访问的运行工件目录。"""

    source: Path
    path: Path
    run_dir: Path
    source_manifest: dict[str, str]

    def version(self) -> str:
        """读取副本当前版本，每次测试或编辑后重新计算，避免复用旧测试结论。"""
        return manifest_version(file_manifest(self.path))

    def original_unchanged(self) -> bool:
        """比较源仓库的任务文件哈希；实际编辑工具从不接收源路径作为写入根目录。"""
        return file_manifest(self.source) == self.source_manifest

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
    original = file_manifest(source)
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
    if file_manifest(work) != original or file_manifest(source) != original:
        raise ToolError("workspace_changed", "源仓库在复制期间变化，副本未通过一致性检查。")
    task = TaskWorkspace(source, work, run_dir, original)
    _filesystem_path(run_dir / "manifest.json").write_text(
        json.dumps(
            {
                "source": str(source),
                "workspace": str(work),
                "files": original,
                "version": manifest_version(original),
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
