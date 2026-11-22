"""固定两侧 Git 代码快照，所有审查差异由 Git diff 生成并解析真实变更行。"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from repoharness.filesystem import filesystem_path
from repoharness.repositories.git import changed_lines
from repoharness.review.schemas import ReviewInput, ReviewSide
from repoharness.tools.base import ToolError
from repoharness.tools.workspace import MAX_READ_BYTES, require_file, resolve_path
from repoharness.workspaces.copy_workspace import (
    TaskWorkspace,
    create_workspace,
)


def relative_path(value: str) -> str:
    """统一仓库相对路径，拒绝绝对路径、父目录跳转和平台特殊路径。"""
    value = value.replace("\\", "/")
    path = PurePosixPath(value)
    if not value or value.startswith("/") or ".." in path.parts or ":" in value or "\x00" in value:
        raise ToolError("invalid_review_path", "请使用不含 .. 的仓库相对路径。")
    if str(path) == ".":
        raise ToolError("invalid_review_path", "请指定文件路径。")
    return path.as_posix()


def read_text(root: Path, name: str) -> tuple[bytes, list[str]]:
    """只读取受边界保护的普通 UTF-8 文件，限制大小并保留原始字节用于哈希。"""
    # 评分副本目录较深，统一使用 Windows 扩展路径读取，避免把长路径误记为漏检。
    path = filesystem_path(resolve_path(root, relative_path(name)))
    require_file(path)
    if path.stat().st_size > MAX_READ_BYTES:
        raise ToolError("review_file_too_large", "文件超过 2 MiB，不能作为本版文本审查证据。")
    raw = path.read_bytes()
    text = raw.decode("utf-8-sig")
    if "\x00" in text:
        raise ToolError("not_text_file", "文件包含 NUL，不能生成文本证据。")
    # 以 LF 定位，规范化 CRLF；字符串中的 Unicode 分隔符不应凭空增加代码行号。
    lines = [line.removesuffix("\r") for line in text.split("\n")]
    if text.endswith("\n"):
        lines.pop()
    if not text:
        lines = []
    if len(lines) > 20000:
        raise ToolError("review_file_too_large", "文件超过 20000 行，请缩小审查范围。")
    return raw, lines


@dataclass
class ChangedFile:
    """保存新增、删除或修改文件的 diff 与两侧实际变更行，不宣称识别重命名。"""

    path: str
    status: str
    base_lines: set[int]
    head_lines: set[int]
    diff: str
    limitation: str | None = None

    def metadata(self) -> dict[str, Any]:
        """返回紧凑文件摘要，避免把全部行号数组放进模型上下文。"""
        return {
            "path": self.path,
            "status": self.status,
            "base_changed_lines": len(self.base_lines),
            "head_changed_lines": len(self.head_lines),
            "limitation": self.limitation,
        }


@dataclass
class ReviewSnapshot:
    """关联固定 base/head 副本、输入说明、内容版本和已计算的文件变更。"""

    base: TaskWorkspace
    head: TaskWorkspace
    specification: ReviewInput
    base_version: str
    head_version: str
    changes: dict[str, ChangedFile]
    change_loader: Callable[[], dict[str, ChangedFile]] | None = None
    base_commit: str | None = None
    head_commit: str | None = None

    def ensure_changes(self) -> None:
        """按需加载器仅在首次读取 diff 时执行，已有固定差异直接复用。"""
        if self.change_loader is not None:
            changes = self.change_loader()
            self.changes = changes
            self.change_loader = None

    def workspace(self, side: ReviewSide) -> TaskWorkspace:
        """按显式侧别返回固定副本，模型不能自行替换审查版本。"""
        return self.base if side == "base" else self.head

    def version(self, side: ReviewSide) -> str:
        """取得启动时固定的版本哈希，而不是分支名或未经核验的 commit 标识。"""
        return self.base_version if side == "base" else self.head_version

    def assert_unchanged(self) -> None:
        """外部修改快照后拒绝继续签发证据或完成审查，避免行号和版本漂移。"""
        if self.base.version() != self.base_version or self.head.version() != self.head_version:
            raise ToolError("review_snapshot_changed", "审查快照已变化，请重新创建审查任务。")

    def metadata(self) -> dict[str, Any]:
        """记录输入来源、固定 tree ID 和已知范围，远端 commit SHA 单独保存。"""
        data: dict[str, Any] = {
            "input_kind": "directory_snapshots",
            "title": self.specification.title,
            "description": self.specification.description,
            "source_kind": self.specification.source_kind,
            "source_url": self.specification.source_url,
            "base": {
                "label": self.specification.base_label,
                "version": self.base_version,
                "source": str(self.base.source),
                "snapshot": str(self.base.path),
            },
            "head": {
                "label": self.specification.head_label,
                "version": self.head_version,
                "source": str(self.head.source),
                "snapshot": str(self.head.path),
            },
            "changed_files": [change.metadata() for change in self.changes.values()],
        }
        if self.head_commit is not None:
            data.update(input_kind="git_revisions", diff_loaded=self.change_loader is None)
            data["base"]["commit_sha"] = self.base_commit
            data["head"]["commit_sha"] = self.head_commit
        return data


def make_change(
    name: str,
    base: TaskWorkspace,
    head: TaskWorkspace,
    before: dict[str, str],
    after: dict[str, str],
    *,
    base_version: str,
    head_version: str,
) -> ChangedFile:
    """用 Git 比较固定两侧的单文件并解析 hunk，二进制和超限文件明确报告限制。"""
    status = "added" if name not in before else "deleted" if name not in after else "modified"
    result = ChangedFile(name, status, set(), set(), "")
    try:
        if name in before:
            read_text(base.path, name)
        if name in after:
            read_text(head.path, name)
    except (ToolError, UnicodeError, OSError) as error:
        result.limitation = (
            error.error_type if isinstance(error, ToolError) else type(error).__name__
        )
        return result
    result.diff = head.versions.git.diff(base_version, head_version, path=name)
    result.base_lines, result.head_lines = changed_lines(result.diff)
    if not result.base_lines and not result.head_lines:
        result.limitation = "变更不包含可定位的文本行（如空文件）"
    return result


def prepare_review(config_path: Path, head: TaskWorkspace) -> ReviewSnapshot:
    """读取可信输入，复制 base 并固定两侧版本；原目录和 Git 状态均不修改。"""
    if not config_path.is_file() or config_path.stat().st_size > 64000:
        raise ValueError("Review 输入必须是小于 64000 字节的 JSON 文件")
    config = ReviewInput.model_validate(json.loads(config_path.read_text(encoding="utf-8-sig")))
    source = Path(config.base_path).expanduser()
    if not source.is_absolute():
        source = config_path.parent / source
    base = create_workspace(source, head.run_dir / "review-base")
    base_state, head_state = base.snapshot(), head.snapshot()
    before, after = base_state.blobs, head_state.blobs
    # 两个目录各有对象库；把固定 base 写入 head 的任务库，才能由 Git 直接比较两棵树。
    # 仅写本次任务工件，不暂存、不提交，也不修改原目录的 .git。
    imported = head.versions.snapshot(base.path, before)
    if imported.tree != base_state.tree:
        raise ToolError("review_snapshot_changed", "导入审查基准时版本发生变化，请重试。")
    changes = {
        name: make_change(
            name,
            base,
            head,
            before,
            after,
            base_version=base_state.tree,
            head_version=head_state.tree,
        )
        for name in sorted(before.keys() | after.keys())
        if before.get(name) != after.get(name)
    }
    snapshot = ReviewSnapshot(base, head, config, base_state.tree, head_state.tree, changes)
    snapshot.assert_unchanged()
    return snapshot
