"""用真实 Git 对象验证版本一致性、编辑绑定、竞争检测与测试失效，不创建提交。"""

import json
import os

import pytest

from repoharness.execution.config import TaskConfig
from repoharness.execution.config import TestEntry as Entry
from repoharness.execution.docker_runner import DockerTestRunner
from repoharness.tools.base import ToolError
from repoharness.tools.edit_file import EditFileTool
from repoharness.workspaces.copy_workspace import create_workspace
from tests.test_day03_execution import FakeCLI


@pytest.fixture
def workspace(tmp_path):
    """创建含嵌套路径、Unicode 和秘密配置的可信源目录，Git 库只存在于任务工件。"""
    source = tmp_path / "source"
    (source / "src").mkdir(parents=True)
    (source / "src/示例 file.py").write_bytes(b"value = 1\r\n")
    (source / ".env").write_text("EXCLUDED_SECRET", encoding="utf-8")
    return create_workspace(source, tmp_path / "runs")


def test_versions_are_real_git_trees_and_blobs(workspace):
    """版本可以由标准 Git 读取；原始换行字节保留，不依赖工作路径或用户索引。"""
    snapshot = workspace.snapshot()
    git = workspace.versions.git
    assert git.run("cat-file", "-t", snapshot.tree).strip() == b"tree"
    blob = snapshot.blobs["src/示例 file.py"]
    assert git.run("cat-file", "-t", blob).strip() == b"blob"
    assert git.blob(snapshot.tree, "src/示例 file.py") == b"value = 1\r\n"
    assert ".env" not in snapshot.blobs
    manifest = json.loads((workspace.run_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["files"] == snapshot.blobs
    assert manifest["files_integrity_algorithm"] == "git_blob"
    assert "git_blobs" not in manifest
    assert manifest["version"] == snapshot.tree and manifest["version_kind"] == "git_tree"
    assert git.run("rev-parse", "--verify", "HEAD", allow_failure=True) == b""
    assert not (workspace.path / ".git").exists()
    other = create_workspace(workspace.source, workspace.run_dir.parent)
    assert other.version() == snapshot.tree


def test_edit_reports_git_objects_and_reverting_restores_version(workspace):
    """每次未提交编辑生成新树，文件 blob 与整树一致，恢复相同内容得到相同版本。"""
    initial = workspace.snapshot()
    result = EditFileTool(workspace).invoke(
        {
            "path": "src/示例 file.py",
            "old_text": "value = 1",
            "new_text": "value = 2",
        }
    )
    changed = workspace.snapshot()
    assert result["before_blob"] == initial.blobs["src/示例 file.py"]
    assert result["after_blob"] == changed.blobs["src/示例 file.py"]
    assert result["workspace_version"] == changed.tree != initial.tree
    assert "before_sha256" not in result and "after_sha256" not in result
    assert (workspace.source / "src/示例 file.py").read_bytes() == b"value = 1\r\n"
    (workspace.path / "src/示例 file.py").write_bytes(b"value = 1\r\n")
    assert workspace.version() == initial.tree


def test_metadata_excluded_but_paths_and_raw_bytes_affect_tree(workspace):
    """Git 内部状态与缓存不进入代码树；路径和真实字节变化仍使旧结论失效。"""
    initial = workspace.version()
    (workspace.path / ".git").mkdir()
    (workspace.path / ".git/arbitrary").write_text("metadata", encoding="utf-8")
    assert workspace.version() == initial
    old = workspace.path / "src/示例 file.py"
    renamed = workspace.path / "src/renamed.py"
    old.rename(renamed)
    renamed_version = workspace.version()
    assert renamed_version != initial
    renamed.write_bytes(b"value = 1\n")
    assert workspace.version() != renamed_version


@pytest.mark.parametrize("restore_before_check", [False, True])
def test_racing_write_invalidates_blob_cache(workspace, monkeypatch, restore_before_check):
    """Git 读取期间代码变动必须拒绝，不能把竞争写入污染到下一次正确快照。"""
    file = workspace.path / "src/示例 file.py"
    file.write_bytes(b"value = 2\n")
    real = workspace.versions.git.run

    def racing(*args, **kwargs):
        """只在实际 Git 读取新文件前插入外部变更。"""
        if args[0] == "hash-object" and "--stdin-paths" in args:
            file.write_bytes(b"value = 3\n")
        result = real(*args, **kwargs)
        if args[0] == "hash-object" and "--stdin-paths" in args and restore_before_check:
            file.write_bytes(b"value = 2\n")
        return result

    monkeypatch.setattr(workspace.versions.git, "run", racing)
    with pytest.raises(ToolError) as caught:
        workspace.snapshot()
    assert caught.value.error_type == "workspace_changed"
    monkeypatch.setattr(workspace.versions.git, "run", real)
    file.write_bytes(b"value = 2\n")
    snapshot = workspace.snapshot()
    assert real("cat-file", "-p", snapshot.blobs["src/示例 file.py"]) == b"value = 2\n"


def test_docker_results_bind_tree_and_detect_changes_during_test(workspace, monkeypatch):
    """测试记录执行前 Git tree；即使容器返回成功，执行期间代码变化也要判为过期。"""
    config = TaskConfig(tests={"visible": Entry(argv=("python", "-m", "pytest"))})
    runner = DockerTestRunner(workspace, config, FakeCLI())
    version = workspace.version()
    monkeypatch.setattr(runner, "_attach", lambda *args: ("passed", False, False))
    result = runner.execute("visible")
    assert result.ok and result.workspace_version == version
    assert workspace.versions.git.run("cat-file", "-t", result.workspace_version).strip() == b"tree"

    def changed(*args):
        """模拟容器执行期间的外部修改，不运行宿主测试。"""
        (workspace.path / "src/示例 file.py").write_bytes(b"value = 4\n")
        return "passed", False, False

    monkeypatch.setattr(runner, "_attach", changed)
    stale = runner.execute("visible")
    assert not stale.ok and stale.error_type == "stale_test_result"
    assert stale.workspace_version == version != workspace.version()


def test_git_object_store_and_code_paths_beyond_windows_limit(workspace, tmp_path):
    """版本对象库本身也支持深层目录，覆盖 Review 评测多层嵌套的实际路径。"""
    from repoharness.filesystem import filesystem_path

    runs = tmp_path / ("a" * 90) / ("b" * 90) / "runs"
    long = create_workspace(workspace.source, runs)
    assert len(str(long.run_dir / "git-versions")) > 260
    if os.name == "nt":
        assert len(str(long.versions.git.root)) <= 200
    initial = long.version()
    result = EditFileTool(long).invoke(
        {
            "path": "src/示例 file.py",
            "old_text": "value = 1",
            "new_text": "value = 2",
        }
    )
    assert result["workspace_version"] != initial
    tree = long.snapshot()
    assert long.versions.git.blob(tree.tree, "src/示例 file.py") == b"value = 2\r\n"
    assert filesystem_path(long.versions.git.root / ".git/objects").is_dir()
