"""统一 Windows 长路径磁盘访问；报告和权限判断仍使用普通绝对路径。"""

import os
from pathlib import Path


def filesystem_path(path: Path) -> Path:
    """仅在磁盘 I/O 边界增加长路径前缀，不改变工作区授权范围。"""
    if os.name != "nt":
        return path
    raw = str(path.absolute())
    if raw.startswith("\\\\?\\"):
        return path
    return Path("\\\\?\\UNC\\" + raw[2:] if raw.startswith("\\\\") else "\\\\?\\" + raw)


def normal_path(path: Path) -> Path:
    """把磁盘 API 返回的扩展路径还原，供相对路径计算和边界检查使用。"""
    raw = str(path)
    if os.name == "nt" and raw.startswith("\\\\?\\UNC\\"):
        return Path("\\\\" + raw[8:])
    if os.name == "nt" and raw.startswith("\\\\?\\"):
        return Path(raw[4:])
    return path
