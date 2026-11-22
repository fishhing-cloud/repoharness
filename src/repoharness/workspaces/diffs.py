"""比较本任务登记的 Git 代码树；辅助比较不触碰 Review 范围与证据状态。"""

from typing import Any

from repoharness.repositories.git import git_path
from repoharness.tools.base import ToolError
from repoharness.workspaces.copy_workspace import TaskWorkspace


def explicit_versions(from_version: str | None, to_version: str | None) -> bool:
    """成对出现时选择辅助比较，不填时保留原任务范围。"""
    if (from_version is None) != (to_version is None):
        raise ToolError("invalid_diff_versions", "from_version 与 to_version 必须同时填写。")
    return from_version is not None


def compare_versions(
    workspace: TaskWorkspace,
    from_version: str,
    to_version: str,
    *,
    path: str | None,
    offset: int,
    max_chars: int,
    other: TaskWorkspace | None = None,
) -> dict[str, Any]:
    """校验登记、按需导入固定另一侧对象，然后分页输出历史差异，不依赖当前文件存在。"""
    versions = workspace.versions
    for identifier in (from_version, to_version):
        if identifier not in versions.registered():
            if other is None or identifier not in other.versions.registered():
                raise ToolError("unknown_version", "只允许比较本任务已登记的完整 Git tree ID。")
            versions.import_version(other.versions, identifier)
    if offset < 0 or not 1 <= max_chars <= 32000:
        raise ToolError("invalid_diff_offset", "offset 必须非负，max_chars 必须在 1–32000 之间。")
    name = git_path(path) if path is not None else None
    text = versions.git.diff(from_version, to_version, name)
    if offset > len(text):
        raise ToolError("invalid_diff_offset", "offset 超出 diff 长度，请按 next_offset 续读。")
    end = min(len(text), offset + max_chars)
    return {
        "comparison_kind": "versions",
        "version_kind": "git_tree",
        "from_version": from_version,
        "to_version": to_version,
        "path": name,
        "offset": offset,
        "diff": text[offset:end],
        "total_chars": len(text),
        "next_offset": end if end < len(text) else None,
        "changed_files": [
            {"status": status, "path": file}
            for status, file in versions.git.changed_paths(from_version, to_version)
        ],
        "note": "辅助版本比较，不计入正式 PR diff 阅读或当前补丁验证。",
    }
