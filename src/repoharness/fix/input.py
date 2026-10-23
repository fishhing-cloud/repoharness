"""读取人提供的 Issue JSON；只加载本地文本，不获取链接或执行其中的内容。"""

import json
from pathlib import Path

from pydantic import ValidationError

from repoharness.fix.schemas import FixInput

MAX_INPUT_BYTES = 64 * 1024


def load_fix_input(path: Path) -> FixInput:
    """有界读取 UTF-8/BOM 文件，校验必填字段，失败时只报告字段名而不回显原文。"""
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_INPUT_BYTES + 1)
    except OSError:
        raise ValueError("无法读取 Fix 输入文件，请检查 REPOHARNESS_FIX_CONFIG。") from None
    if len(raw) > MAX_INPUT_BYTES:
        raise ValueError("Fix 输入文件不能超过 64 KiB，请精简 Issue 描述。")
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeError, ValueError, RecursionError):
        raise ValueError("Fix 输入文件必须是合法的 UTF-8 JSON 对象。") from None
    try:
        return FixInput.model_validate(data)
    except ValidationError as error:
        fields = [
            ".".join(str(part) for part in issue["loc"]) or "(root)"
            for issue in error.errors(include_input=False, include_context=False)[:8]
        ]
        raise ValueError("Fix 输入字段不合法，请检查：" + "、".join(fields)) from None
