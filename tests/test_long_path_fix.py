"""长路径必须贯穿复制、Fix 基准、读写及补丁，不能只验证复制成功。"""

import os
from pathlib import Path

import pytest

from repoharness.execution.config import TaskConfig
from repoharness.filesystem import filesystem_path, normal_path
from repoharness.fix.patch import PatchSnapshot
from repoharness.tools.edit_file import EditFileTool
from repoharness.tools.list_files import ListFilesTool
from repoharness.tools.read_file import ReadFileTool
from repoharness.tools.search_text import SearchTextTool
from repoharness.workspaces.copy_workspace import create_workspace


@pytest.mark.skipif(os.name != "nt", reason="Windows 长路径行为")
def test_full_fix_file_cycle_beyond_260_characters(tmp_path):
    """保持普通展示路径和权限边界，在超过 260 字符的副本内完成真实文件操作。"""
    source = tmp_path / "source"
    source.mkdir()
    relative = ("a" * 80) + "/" + ("b" * 80) + "/module.py"
    target = source / relative
    filesystem_path(target.parent).mkdir(parents=True)
    filesystem_path(target).write_text("value = 1\n", encoding="utf8")
    runs = tmp_path / "runs"
    workspace = create_workspace(source, runs)
    assert len(str(workspace.path / relative)) > 260
    assert normal_path(filesystem_path(workspace.path)) == workspace.path
    snapshot = PatchSnapshot(workspace, TaskConfig())
    assert "value = 1" in ReadFileTool(workspace.path).invoke({"file_path": relative})
    assert (
        ListFilesTool(workspace.path).invoke({"path": str(Path(relative).parent)})["entries"][0][
            "path"
        ]
        == relative
    )
    assert SearchTextTool(workspace.path).invoke({"query": "value"})["matches"]
    EditFileTool(workspace).invoke(
        {"path": relative, "old_text": "value = 1", "new_text": "value = 2"}
    )
    assert "+value = 2" in snapshot.build().text
    assert workspace.original_unchanged()
    with pytest.raises(PermissionError):
        ReadFileTool(workspace.path).invoke({"file_path": "../../outside.py"})
