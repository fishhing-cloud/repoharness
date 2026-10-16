"""Shared file boundary and traversal helpers for repository tools."""

import os
from collections.abc import Iterator
from pathlib import Path

IGNORED_DIRS = {
    ".git",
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


def private_name(name: str) -> bool:
    return name == ".git" or name == ".env" or (name.startswith(".env.") and name != ".env.example")


def resolve_path(workspace: Path, relative: str) -> Path:
    path = (workspace / relative).resolve()
    if not path.is_relative_to(workspace):
        raise PermissionError("Path escapes workspace.")
    if any(private_name(part) for part in path.relative_to(workspace).parts):
        raise PermissionError("Configuration secrets and Git internals are not tool inputs.")
    return path


def iter_files(workspace: Path, path: Path) -> Iterator[Path]:
    if path.is_file():
        yield path
        return
    if not path.is_dir():
        raise FileNotFoundError(path.name)
    for root, directories, filenames in os.walk(path, followlinks=False):
        directories[:] = sorted(
            name
            for name in directories
            if name not in IGNORED_DIRS
            and not private_name(name)
            and not (Path(root) / name).is_symlink()
        )
        for name in sorted(filenames):
            if private_name(name):
                continue
            try:
                candidate = resolve_path(workspace, str(Path(root) / name))
            except (PermissionError, OSError):
                continue
            if candidate.is_file():
                yield candidate
