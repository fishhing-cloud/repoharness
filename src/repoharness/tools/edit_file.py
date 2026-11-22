"""精确编辑任务副本并返回版本证据；任务模式与文件权限由 Registry 的前置 Hook 检查。"""

import os
import tempfile
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from repoharness.contracts import ToolDefinition
from repoharness.filesystem import filesystem_path, normal_path
from repoharness.tools.base import ToolError
from repoharness.tools.workspace import MAX_READ_BYTES, require_file, resolve_path
from repoharness.workspaces.copy_workspace import TaskWorkspace, create_workspace


class EditFileArgs(BaseModel):
    """限制编辑目标和替换文本；禁止用空匹配实现隐式整文件覆盖。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    path: str = Field(min_length=1, max_length=4096)
    old_text: str = Field(min_length=1, max_length=32000)
    new_text: str = Field(max_length=32000)


class EditFileTool:
    """以任务副本为操作根，校验路径与唯一匹配，拒绝覆盖执行期间已变化的文件。"""

    def __init__(self, workspace: TaskWorkspace) -> None:
        """绑定任务副本及版本记录；Agent 调用的权限检查由 Registry 统一负责。"""
        self.workspace = workspace

    @property
    def definition(self) -> ToolDefinition:
        """向模型说明仅支持唯一精确匹配，以及 Review/测试文件的写入限制。"""
        return ToolDefinition(
            name="edit_file",
            description=(
                "Replace exactly one occurrence of old_text in a permitted production file. "
                "Fix mode only. Never edits the original repository, tests or task configuration. "
                "Read the exact text first; zero or multiple matches are errors."
            ),
            parameters=EditFileArgs.model_json_schema(),
        )

    def invoke(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """校验参数、路径和匹配后原子替换文件，输出哈希及版本；不重复检查任务权限。"""
        args = EditFileArgs.model_validate(arguments)
        workspace = self.workspace
        path = resolve_path(workspace.path, args.path)
        require_file(path)
        if filesystem_path(path).stat().st_size > MAX_READ_BYTES:
            raise ToolError("file_too_large", "编辑文件超过 2 MiB，请缩小任务。")
        original = filesystem_path(path).read_bytes()
        text = original.decode("utf-8")
        position = text.find(args.old_text)
        if position < 0:
            raise ToolError("edit_no_match", "旧文本没有匹配，请重新读取文件并保留实际空格和换行。")
        if text.find(args.old_text, position + 1) >= 0:
            raise ToolError("edit_ambiguous", "旧文本存在多个匹配，请增加上下文使其唯一。")
        changed = (text[:position] + args.new_text + text[position + len(args.old_text) :]).encode(
            "utf-8"
        )
        if len(changed) > MAX_READ_BYTES:
            raise ToolError("file_too_large", "修改后的文件超过 2 MiB，拒绝写入。")
        before = workspace.versions.blob(original)
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=filesystem_path(path.parent), prefix=".repoharness-edit-", delete=False
            ) as stream:
                temporary = normal_path(Path(stream.name))
                stream.write(changed)
            if filesystem_path(path).read_bytes() != original:
                raise ToolError("edit_conflict", "文件在编辑期间变化，拒绝覆盖；请重新读取。")
            resolve_path(workspace.path, str(path))
            os.replace(filesystem_path(temporary), filesystem_path(path))
        finally:
            if temporary is not None and filesystem_path(temporary).exists():
                if not temporary.resolve().is_relative_to(workspace.path):
                    raise PermissionError("Temporary edit file escaped workspace")
                filesystem_path(temporary).unlink()
        change = {
            "path": path.relative_to(workspace.path).as_posix(),
            "before_blob": before,
            "after_blob": workspace.versions.blob(changed),
            "workspace_version": workspace.version(),
            "version_kind": "git_tree",
        }

        # 变更证据随 ToolResult 交给公共记录器，不额外写独立编辑事件。
        return change


if __name__ == "__main__":
    workspace = create_workspace(
        Path("E:\\python_code\\learn_git"),
        Path("E:\\python_code\\repo_harness\\repoharness-runs"),
    )
    print("副本已创建:", workspace.path)

    # 直接调用仅用于可信样例调试；Agent 运行时必须经过带任务策略的 Registry。
    tool = EditFileTool(workspace)

    # 选取副本中第一个可编辑的生产 .py 文件演示编辑效果
    target = "my_repo/file1.txt"
    if target is None:
        print("副本里没有可编辑的 .py 文件，无法演示 edit_file。")
    else:
        file_path = workspace.path / target
        content = file_path.read_text(encoding="utf-8")
        result = tool.invoke({"path": target, "old_text": "好", "new_text": "不好"})
        print("edit_file 返回:", result)
        print("原始仓库未被改动:", workspace.original_unchanged())
        print("编辑后的副本内容:\n", file_path.read_text(encoding="utf-8"))
