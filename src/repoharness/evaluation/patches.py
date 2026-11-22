"""在独立评测副本应用严格文本补丁，不调用 Git，不使用模糊匹配。"""

import json
import re
from pathlib import Path

from repoharness.execution.config import TaskConfig
from repoharness.permissions.policy import check_editable_path
from repoharness.tools.workspace import resolve_path


def patch_path(label: str) -> str | None:
    """解析补丁侧别及引用路径，路径边界交给工作区解析器。"""
    label = label.rstrip("\r\n")
    if label == "/dev/null":
        return None
    if label.startswith('"'):
        original = label
        label, end = json.JSONDecoder().raw_decode(original)
        if original[end:] and not original[end:].startswith("\t"):
            raise ValueError("引用路径后只能包含制表符分隔的补丁头信息")
    else:
        # Git 会在含空格的未引用文件名后追加 TAB；标准补丁的时间戳也以 TAB 分隔。
        label = label.split("\t", 1)[0]
    if not label.startswith(("a/", "b/")):
        raise ValueError("补丁路径必须含 a/ 或 b/ 前缀")
    return label[2:]


def apply_patch(
    root: Path, text: str, config: TaskConfig, *, tests_only: bool = False
) -> list[str]:
    """先完整校验所有 hunk，再统一写入；Agent 补丁与隐藏测试补丁使用不同权限。"""
    lines = text.splitlines(keepends=True)
    index = 0
    changes: dict[str, bytes | None] = {}
    while index < len(lines):
        if not lines[index].startswith("--- "):
            index += 1
            continue
        old = patch_path(lines[index][4:])
        if index + 1 >= len(lines) or not lines[index + 1].startswith("+++ "):
            raise ValueError("补丁缺少目标文件")
        new = patch_path(lines[index + 1][4:])
        name = new or old
        if not name or (old and new and old != new):
            raise ValueError("本版评测拒绝重命名或空路径补丁")
        path = resolve_path(root, name)
        if name in changes:
            raise ValueError("同一文件不能重复声明")
        if tests_only:
            if not any(part in {"tests", "test", "testing"} for part in Path(name).parts):
                raise ValueError("隐藏测试补丁包含非测试路径")
        else:
            check_editable_path(name, config)
            if old is None or new is None:
                raise ValueError("当前 Fix 边界只允许修改已有生产文件")
        original = path.read_bytes().decode("utf-8").splitlines(keepends=True) if old else []
        output: list[str] = []
        cursor = 0
        index += 2
        hunks = 0
        while index < len(lines) and not lines[index].startswith(("diff --git ", "--- ")):
            match = re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", lines[index])
            if not match:
                index += 1
                continue
            start = max(0, int(match[1]) - 1)
            if start < cursor or start > len(original):
                raise ValueError("补丁位置不匹配")
            output.extend(original[cursor:start])
            cursor = start
            expected_old = int(match[2]) if match[2] is not None else 1
            expected_new = int(match[4]) if match[4] is not None else 1
            seen_old = seen_new = 0
            index += 1
            while index < len(lines) and (seen_old < expected_old or seen_new < expected_new):
                line = lines[index]
                if not line.startswith((" ", "+", "-")):
                    raise ValueError("补丁 hunk 内容不合法")
                payload = line[1:]
                if index + 1 < len(lines) and lines[index + 1].startswith("\\ No newline"):
                    payload = payload.removesuffix("\n")
                    advance = 2
                else:
                    advance = 1
                if line[0] in " -":
                    if cursor >= len(original) or original[cursor] != payload:
                        raise ValueError(f"补丁上下文不匹配：{name}:{cursor + 1}")
                    cursor += 1
                    seen_old += 1
                if line[0] in " +":
                    output.append(payload)
                    seen_new += 1
                index += advance
            if (seen_old, seen_new) != (expected_old, expected_new):
                raise ValueError("补丁 hunk 行数不匹配")
            hunks += 1
        if not hunks:
            raise ValueError("补丁文件没有 hunk")
        output.extend(original[cursor:])
        changes[name] = "".join(output).encode("utf-8") if new else None
    if not changes:
        raise ValueError("没有可应用的补丁")
    for name, content in changes.items():
        path = resolve_path(root, name)
        if content is None:
            path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
    return list(changes)
