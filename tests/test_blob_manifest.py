"""验证文件清单统一为真实 Git blob，原仓库不变，旧记录只读兼容。"""

import hashlib
import shutil

import pytest

from repoharness.repositories.git import GitRepository, read_blob_ids
from repoharness.workspaces.copy_workspace import build_blob_manifest, create_workspace
from repoharness.workspaces.manifest_compat import matches_saved_files
from tests.github_fixtures import history


def test_git_manifest_reads_uncommitted_bytes_without_touching_metadata(tmp_path):
    """已有 Git 仓库直接得到实际代码 blob，索引、HEAD、配置及对象库均不被清单读取修改。"""
    source = tmp_path / "source"
    git = GitRepository(source)
    git.initialize()
    file = source / "code.py"
    file.write_bytes(b"value = 1\r\n")
    (source / ".env").write_text("PRIVATE_NOT_HASHED", encoding="utf-8")
    before = {
        str(path.relative_to(source)): path.read_bytes()
        for path in (source / ".git").rglob("*")
        if path.is_file()
    }
    first = build_blob_manifest(source)
    expected = git.hash_files([file])[0]
    assert first == {"code.py": expected} and len(expected) == 40
    file.write_bytes(b"value = 2\r\n")
    assert build_blob_manifest(source)["code.py"] != expected
    after = {
        str(path.relative_to(source)): path.read_bytes()
        for path in (source / ".git").rglob("*")
        if path.is_file()
    }
    assert before == after


def test_real_worktree_git_pointer_and_plain_directory_use_same_blob_ids(tmp_path):
    """工作树的 .git 指针不能混入清单；是否保留 Git 历史不影响相同字节的版本 ID。"""
    graph = history(tmp_path)
    repository = GitRepository(tmp_path / "repository")
    repository.initialize()
    shutil.copytree(graph["objects"], repository.root / ".git/objects", dirs_exist_ok=True)
    repository.checkout(graph["head"])
    worktree = tmp_path / "linked"
    repository.materialize(worktree, graph["head"])
    assert (worktree / ".git").is_file()
    expected = build_blob_manifest(worktree)
    assert ".git" not in expected
    assert expected == build_blob_manifest(repository.root)
    copied = create_workspace(worktree, tmp_path / "runs")
    assert expected == build_blob_manifest(copied.path) == copied.source_manifest
    assert expected == copied.snapshot().blobs
    assert copied.original_unchanged()


def test_no_git_history_and_special_paths_still_use_git_objects(tmp_path):
    """没有 .git 的目录使用相同 Git 标识，并保留 Unicode、空格、空文件和 CRLF 原文。"""
    source = tmp_path / "plain"
    source.mkdir()
    (source / "示例 file.py").write_bytes(b"value = 1\r\n")
    (source / "empty").write_bytes(b"")
    first = build_blob_manifest(source)
    assert not (source / ".git").exists()
    names = list(first)
    assert list(first.values()) == read_blob_ids([source / name for name in names])
    (source / "示例 file.py").write_bytes(b"value = 1\n")
    assert build_blob_manifest(source)["示例 file.py"] != first["示例 file.py"]


@pytest.mark.parametrize("kind", ["git_blob", "legacy_sha256"])
def test_saved_manifest_checks_old_and_new_without_rewriting(tmp_path, kind):
    """已有缓存和报告保持原样，任何实际代码修改都必须使来源核验失败。"""
    source = tmp_path / "source"
    source.mkdir()
    file = source / "code.py"
    original = b"value = 1\n"
    file.write_bytes(original)
    saved = (
        build_blob_manifest(source)
        if kind == "git_blob"
        else {
            "code.py": hashlib.sha256(original).hexdigest(),
        }
    )
    saved_before = dict(saved)
    assert matches_saved_files(source, saved)
    file.write_bytes(b"value = 2\n")
    assert not matches_saved_files(source, saved)
    assert saved == saved_before
    assert not matches_saved_files(source, {"../secret": "f" * 64})
