"""验证目录 Review 的真实 Git diff、变更行和原有文本边界，不调用在线模型。"""

import json

import pytest

from repoharness.review.snapshot import prepare_review
from repoharness.workspaces.copy_workspace import create_workspace


def make_review(tmp_path, before, after):
    """用独立原始目录固定两侧字节，让真实工作副本和 Git 对象生成审查差异。"""
    base, head = tmp_path / "base", tmp_path / "head"
    base.mkdir()
    head.mkdir()
    name = "示例 file.py"
    (base / name).write_bytes(before)
    (head / name).write_bytes(after)
    specification = tmp_path / "review.json"
    specification.write_text(
        json.dumps(
            {
                "title": "Git diff regression",
                "description": "Check the fixed snapshots.",
                "base_path": str(base),
            }
        ),
        encoding="utf-8",
    )
    workspace = create_workspace(head, tmp_path / "runs")
    return prepare_review(specification, workspace), name


@pytest.mark.parametrize(
    "before,after",
    [
        (b"old\r\n", b"new\r\n"),
        (b"old", b"new"),
        (b"value = 1", b"value = 1\n"),
    ],
)
def test_directory_diff_and_lines_come_from_git(tmp_path, before, after):
    """CRLF、无 EOF 和只补末尾换行都使用真实 Git hunk，不能再按归一化行猜测变化。"""
    snapshot, name = make_review(tmp_path, before, after)
    change = snapshot.changes[name]
    expected = snapshot.head.versions.git.diff(
        snapshot.base_version, snapshot.head_version, path=name
    )
    assert change.diff == expected and expected.startswith("diff --git ")
    assert change.base_lines == change.head_lines == {1}
    assert change.limitation is None
    assert snapshot.head.versions.git.blob(snapshot.base_version, name) == before
    assert snapshot.head.versions.git.blob(snapshot.head_version, name) == after
    assert (snapshot.base.source / name).read_bytes() == before
    assert (snapshot.head.source / name).read_bytes() == after


def test_unicode_separator_does_not_create_a_fake_added_line(tmp_path):
    """Unicode 分隔符后的加号仍在字符串内，不能被当作另一个 Git diff 新增行。"""
    before = b"text = 'old'\nafter = 2\n"
    after = "text = 'x\u2028+still_one_line'\nafter = 2\n".encode("utf-8")
    snapshot, name = make_review(tmp_path, before, after)
    assert snapshot.changes[name].base_lines == snapshot.changes[name].head_lines == {1}


@pytest.mark.parametrize(
    "before,limitation",
    [
        (b"bad\x00\n", "not_text_file"),
        (b"bad\xff\n", "UnicodeDecodeError"),
        (b"x" * (2 * 1024 * 1024 + 1), "review_file_too_large"),
    ],
    ids=["binary", "invalid-utf8", "oversized"],
)
def test_native_diff_preserves_review_text_limits(tmp_path, before, limitation):
    """替换差异算法不能开放二进制、非 UTF-8 或超限文件正文，范围与限制仍可见。"""
    snapshot, name = make_review(tmp_path, before, b"value = 2\n")
    change = snapshot.changes[name]
    assert change.limitation == limitation and change.diff == ""
    assert not change.base_lines and not change.head_lines
