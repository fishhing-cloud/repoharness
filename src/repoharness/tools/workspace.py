"""统一仓库路径边界、文件类型检查、名称匹配与有限目录遍历。"""

import os
import stat
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from time import monotonic

from repoharness.filesystem import filesystem_path, normal_path
from repoharness.tools.base import ToolError

IGNORED_DIRS = {
    ".git",
    ".repoharness",
    ".idea",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    "build",
    "dist",
}
MAX_SCAN_ENTRIES = 10000
MAX_SCAN_SECONDS = 5
MAX_READ_BYTES = 2 * 1024 * 1024


def private_name(name: str) -> bool:
    """排除真实环境配置和 Git 内部文件；允许读取不含真实密钥的 .env.example。"""
    name = name.rstrip(" .").casefold()
    return name == ".git" or name == ".env" or (name.startswith(".env.") and name != ".env.example")


def validate_workspace(workspace: Path) -> Path:
    """在工具创建时解析仓库根目录，提前拒绝不存在或非目录的工作区。"""
    root = workspace.resolve()
    if not root.is_dir():
        raise ValueError("workspace must be an existing directory.")
    return root


def resolve_path(workspace: Path, relative: str) -> Path:
    """检查请求路径及符号链接目标，拒绝越界、秘密文件和 Windows 备用数据流。"""
    if not relative or "\x00" in relative:
        raise ToolError("invalid_path", "路径不能为空或包含 NUL 字符，请使用仓库内路径。")
    requested = workspace / relative
    if any(private_name(part) for part in requested.parts):
        raise PermissionError("Configuration secrets and Git internals are not tool inputs.")
    path = requested.resolve()
    if not path.is_relative_to(workspace):
        raise PermissionError("Path escapes workspace.")
    parts = path.relative_to(workspace).parts
    if any(private_name(part) or ":" in part for part in parts):
        raise PermissionError("Private files and alternate data streams are not tool inputs.")
    return path


def require_file(path: Path) -> None:
    """只允许读取普通文件，避免将目录、管道或设备当成代码文本打开。"""
    mode = filesystem_path(path).stat().st_mode
    if stat.S_ISDIR(mode):
        raise IsADirectoryError
    if not stat.S_ISREG(mode):
        raise ToolError("unsupported_file", "该路径不是普通文件，请选择代码或文本文件。")


def validate_pattern(pattern: str) -> str:
    """把模式统一为相对路径，拒绝空模式、绝对路径和父目录跳转。"""
    pattern = pattern.replace("\\", "/")
    parts = PurePosixPath(pattern).parts
    if (
        not pattern
        or pattern in {".", "/"}
        or pattern.startswith("/")
        or ".." in parts
        or ":" in pattern
    ):
        raise ToolError(
            "invalid_arguments", "pattern 应是仓库相对文件模式，例如 *.py 或 **/test_*.py。"
        )
    return pattern


def match_pattern(relative: str, pattern: str) -> bool:
    """按 POSIX 风格相对路径匹配文件名，兼容 **/*.py 对根目录文件的匹配。"""
    pattern = pattern.replace("\\", "/")
    path = PurePosixPath(relative)
    return path.match(pattern) or (pattern.startswith("**/") and path.match(pattern[3:]))


def _walk_error(error: OSError) -> None:
    """将遍历失败交给上层报告，避免把无权限目录误报为没有匹配。"""
    raise error


def iter_files(workspace: Path, path: Path) -> Iterator[Path]:
    """稳定遍历可见普通文件，并限制条目数和耗时；不跟随符号链接目录。"""
    if filesystem_path(path).is_file():
        require_file(path)
        yield path
        return
    if not filesystem_path(path).exists():
        raise FileNotFoundError
    if not filesystem_path(path).is_dir():
        raise NotADirectoryError
    visited = 0
    deadline = monotonic() + MAX_SCAN_SECONDS
    for root, directories, filenames in os.walk(
        filesystem_path(path), followlinks=False, onerror=_walk_error
    ):
        visited += len(directories) + len(filenames) + 1
        if visited > MAX_SCAN_ENTRIES or monotonic() > deadline:
            raise ToolError("scan_limit", "目录扫描达到条目或时间上限，请缩小 path 范围。")
        directories[:] = sorted(
            name
            for name in directories
            if name.casefold() not in IGNORED_DIRS
            and not private_name(name)
            and not (Path(root) / name).is_symlink()
            and not (Path(root) / name).is_junction()
        )
        for name in sorted(filenames):
            if private_name(name):
                continue
            if monotonic() > deadline:
                raise ToolError("scan_limit", "目录扫描达到时间上限，请缩小 path 范围。")
            try:
                candidate = resolve_path(workspace, str(normal_path(Path(root) / name)))
            except (PermissionError, OSError):
                continue
            if filesystem_path(candidate).is_file():
                yield candidate
