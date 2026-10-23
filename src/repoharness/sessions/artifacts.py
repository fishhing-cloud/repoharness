"""提供与任务类型无关的原子工件写入，避免业务模块之间相互依赖。"""

import json
import os
import tempfile
from pathlib import Path
from typing import Any


def atomic_write(path: Path, content: str, *, newline: str | None = None) -> None:
    """在目标目录写临时文件再原子替换，异常时清理本次创建的临时文件。"""
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline=newline,
            dir=path.parent,
            prefix=".repoharness-",
            delete=False,
        ) as stream:
            temporary = Path(stream.name)
            stream.write(content)
        os.replace(temporary, path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def write_json(path: Path, value: Any) -> None:
    """保留中文输出格式化 JSON，单个文件通过原子替换保存。"""
    atomic_write(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")
