"""只读核验历史文件清单；新运行始终生成 Git blob 清单，不重写旧工件。"""

import hashlib
import re
from pathlib import Path
from typing import Any

from repoharness.filesystem import filesystem_path
from repoharness.workspaces.copy_workspace import build_blob_manifest


def matches_saved_files(root: Path, saved: Any) -> bool:
    """优先比较 Git blob；仅当旧记录保存 SHA-256 时按原算法核验，不混用两类 ID。"""
    current = build_blob_manifest(root)
    if not isinstance(saved, dict) or saved.keys() != current.keys():
        return False
    if saved == current:
        return True
    if not all(
        isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) for value in saved.values()
    ):
        return False
    # 旧工件不能凭字段改名就成为 Git 版本；兼容入口不参与新工作区的版本或缓存键。
    for name in current:
        with filesystem_path(root / name).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != saved[name]:
                return False
    return True
