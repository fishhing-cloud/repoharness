"""确保裸测试函数名不会被当成路径，也不会因为重名而错误计分。"""

import pytest

from repoharness.evaluation.fix import normalize_test_ids


def test_bare_labels_are_mapped_without_executing_tests(tmp_path):
    """只解析源码结构，映射顶层函数及类方法，不执行文件顶层代码。"""
    path = tmp_path / "test_math.py"
    path.write_text(
        "raise RuntimeError('must not execute')\n"
        "def test_add(): pass\nclass TestMath:\n def test_sub(self): pass\n",
        encoding="utf-8",
    )
    assert normalize_test_ids(tmp_path, [path.name], ["test_add", "test_sub"]) == [
        "test_math.py::test_add", "test_math.py::TestMath::test_sub"
    ]


@pytest.mark.parametrize("label", ["test_duplicate", "test_missing"])
def test_ambiguous_or_missing_labels_are_not_guessed(tmp_path, label):
    """找不到或同名多处时明确失败，不能扩大匹配范围来伪造通过。"""
    for name in ("test_a.py", "test_b.py"):
        (tmp_path / name).write_text("def test_duplicate(): pass\n", encoding="utf-8")
    with pytest.raises(ValueError, match="无法唯一映射"):
        normalize_test_ids(tmp_path, ["test_a.py", "test_b.py"], [label])


def test_canonical_labels_remain_unchanged(tmp_path):
    """已有文件和参数化节点的任务保持原语义，无需额外索引。"""
    labels = ["tests/test_api.py::test_case[a]"]
    assert normalize_test_ids(tmp_path, [], labels) == labels
