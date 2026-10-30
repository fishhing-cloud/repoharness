"""定义模型可选择的公开测试范围，并将结构化选择转换为受控测试命令。"""

import re
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field
from repoharness.execution.config import TestEntry
from repoharness.tools.base import ToolError
from repoharness.tools.workspace import IGNORED_DIRS, private_name, resolve_path

TestTarget = Annotated[str, Field(min_length=1, max_length=2048)]


class TestSelection(BaseModel):
    """只接收仓库相对目标和收集开关；不能指定命令、环境、镜像或 pytest 选项。"""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    targets: list[TestTarget] = Field(default_factory=list, max_length=16)
    collect_only: bool = False


def validate_targets(workspace: Path, targets: list[str]) -> list[str]:
    """解析目录、文件及 pytest node ID，拒绝越界、私有路径、选项和不存在的目标。"""
    root = workspace.resolve()
    normalized = []
    for target in targets:
        path_part, separator, node = target.partition("::")
        path_part = path_part.replace("\\", "/")
        relative = PurePosixPath(path_part)
        if (
            not path_part
            or any(ord(char) < 32 or ord(char) == 127 for char in target)
            or path_part.startswith(("-", "/"))
            or PureWindowsPath(path_part).drive
            or ".." in relative.parts
            or any(char in path_part for char in "*?[]:")
            or any(part.casefold() in IGNORED_DIRS or private_name(part) for part in relative.parts)
            or separator
            and (not node or any(not part for part in node.split("::")))
        ):
            raise ToolError(
                "invalid_test_target",
                "targets 只接受仓库内现有目录、Python 文件或 pytest node ID。",
            )
        try:
            path = resolve_path(root, path_part)
        except (PermissionError, OSError) as error:
            raise ToolError(
                "invalid_test_target", "测试目标不能越过任务工作区或访问私有路径。"
            ) from error
        if not path.exists() or not (path.is_file() or path.is_dir()):
            raise ToolError("invalid_test_target", "测试目标不存在，请先用文件工具确认路径。")
        if (path.is_file() and path.suffix != ".py") or (separator and not path.is_file()):
            raise ToolError("invalid_test_target", "node ID 必须指向 Python 测试文件。")
        value = path.relative_to(root).as_posix()
        if separator:
            value += "::" + node
        if value not in normalized:
            normalized.append(value)
    return normalized


def selected_entry(workspace: Path, entry: TestEntry, selection: TestSelection) -> TestEntry:
    """替换 pytest 的预设测试范围；无目标时遵循仓库默认发现，不携带任务特定文件。"""
    targets = validate_targets(workspace, selection.targets)
    executable = Path(entry.argv[0]).name.lower()
    if re.fullmatch(r"python(?:\d+(?:\.\d+)*)?(?:\.exe)?", executable) and entry.argv[1:3] == (
        "-m",
        "pytest",
    ):
        prefix = entry.argv[:3]
    elif executable in {"pytest", "pytest.exe"}:
        prefix = entry.argv[:1]
    else:
        if targets or selection.collect_only:
            raise ToolError(
                "unsupported_test_selection",
                "当前框架暂不支持目标筛选或收集；可省略 targets 执行仓库默认测试。",
            )
        return entry
    argv = (*prefix, "-q")
    if selection.collect_only:
        argv += ("--collect-only",)
    if targets:
        # project_root 可能改变容器当前目录，绝对容器路径仍对应仓库根目录。
        argv += ("--", *("/work/repo/" + target for target in targets))
    return entry.model_copy(update={"argv": argv})
