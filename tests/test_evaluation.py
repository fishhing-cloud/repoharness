"""验证补丁边界、JUnit 判分与隐藏测试隔离，所有仓库代码执行由模拟 Runner 替代。"""

import json

import pytest

from repoharness.contracts import RunResult, TokenUsage
from repoharness.evaluation.fix import FixEvaluator, grade_group, read_junit
from repoharness.evaluation.patches import apply_patch
from repoharness.execution.config import TaskConfig
from repoharness.execution.result import ExecutionResult
from repoharness.tools.base import ToolError

PATCH = "--- a/code.py\n+++ b/code.py\n@@ -1 +1 @@\n-value = 0\n+value = 1\n"
HIDDEN = (
    "--- a/tests/test_code.py\n+++ b/tests/test_code.py\n"
    "@@ -1 +1 @@\n-assert True\n+assert value == 1\n"
)


def test_patch_requires_exact_context_and_protects_tests(tmp_path):
    """补丁不模糊匹配、不修改受保护测试；失败时保留原文件。"""
    (tmp_path / "code.py").write_bytes(b"value = 0\n")
    with pytest.raises(ValueError, match="上下文"):
        apply_patch(tmp_path, PATCH.replace("-value = 0", "-value = 9"), TaskConfig())
    assert (tmp_path / "code.py").read_text() == "value = 0\n"
    with pytest.raises(ToolError):
        apply_patch(tmp_path, HIDDEN, TaskConfig())
    assert apply_patch(tmp_path, PATCH, TaskConfig()) == ["code.py"]
    assert (tmp_path / "code.py").read_text() == "value = 1\n"


def test_patch_rejects_traversal_and_non_test_hidden_files(tmp_path):
    """隐藏补丁也不能改生产文件或通过路径越界。"""
    with pytest.raises((ToolError, PermissionError, ValueError)):
        apply_patch(tmp_path, PATCH.replace("code.py", "../outside.py"), TaskConfig())
    with pytest.raises(ValueError, match="非测试"):
        apply_patch(tmp_path, PATCH, TaskConfig(), tests_only=True)


def test_junit_keeps_missing_failure_and_skip_semantics(tmp_path):
    """F2P 的跳过不能算修好，P2P 单独报告保留状态，缺失记录不算成功。"""
    path = tmp_path / "report.xml"
    path.write_text(
        '<testsuite><testcase classname="tests.test_code" name="test_a"/>'
        '<testcase classname="tests.test_code" name="test_b"><skipped/></testcase>'
        '<testcase classname="tests.test_code" name="test_c"><failure/></testcase></testsuite>'
    )
    records = read_junit(path)
    expected = [
        "tests/test_code.py::test_a",
        "tests/test_code.py::test_b",
        "tests/test_code.py::test_missing",
    ]
    assert grade_group(expected, records, maintenance=False)["passed"] == 1
    assert grade_group(expected, records, maintenance=True)["passed"] == 2
    assert not grade_group(["tests/test_code.py::test_c"], records, maintenance=False)[
        "all_satisfied"
    ]


@pytest.mark.parametrize("xml", ["<testsuite/>", '<!DOCTYPE a [<!ENTITY a "bad">]><testsuite/>'])
def test_empty_or_entity_reports_rejected(tmp_path, xml):
    """没有实际测试记录或包含实体的报告都不能成为成功证据。"""
    path = tmp_path / "report.xml"
    path.write_text(xml)
    with pytest.raises(ValueError):
        read_junit(path)


def test_ambiguous_test_class_is_not_matched():
    """同名测试来自两个模块时，不通过尾部匹配猜测正确标签。"""
    records = [
        {"name": "test_a", "classname": module, "file": "", "status": "passed"}
        for module in ("one.test_code", "two.test_code")
    ]
    assert grade_group(["tests/test_code.py::test_a"], records, maintenance=False)["passed"] == 0


@pytest.mark.parametrize("fixed", [False, True])
def test_evaluation_uses_fresh_private_copy_and_full_report(tmp_path, monkeypatch, fixed):
    """判分只在新副本应用隐藏测试；模拟缺陷与正确补丁能被区别，原仓库不变。"""
    task = tmp_path / "data/tasks/fix/sample"
    private = tmp_path / "data/evaluation/fix/sample"
    (task / "repo/tests").mkdir(parents=True)
    private.mkdir(parents=True)
    (task / "repo/code.py").write_bytes(b"value = 0\n")
    (task / "repo/tests/test_code.py").write_bytes(b"assert True\n")
    (private / "original-instance.json").write_text(
        json.dumps(
            {
                "instance_id": "sample",
                "patch": PATCH,
                "test_patch": HIDDEN,
                "FAIL_TO_PASS": ["tests/test_code.py::test_a"],
                "PASS_TO_PASS": [],
            }
        )
    )

    def execute(runner, entry):
        """检查评测工作区独立，再输出结构化 JUnit；不运行源仓库中的测试。"""
        assert runner.workspace.path != task / "repo"
        assert (runner.workspace.path / "tests/test_code.py").read_text() == "assert value == 1\n"
        passing = (runner.workspace.path / "code.py").read_text() == "value = 1\n"
        report = runner.workspace.run_dir / "junit.xml"
        report.write_text(
            '<testsuite><testcase classname="tests.test_code" name="test_a">'
            + ("" if passing else "<failure/>")
            + "</testcase></testsuite>"
        )
        return ExecutionResult(
            entry=entry,
            argv=[],
            workspace_version=runner.workspace.version(),
            exit_code=0 if passing else 1,
            ok=passing,
            error_type=None if passing else "tests_failed",
            reports={"junit.xml": str(report)},
        )

    monkeypatch.setattr("repoharness.evaluation.fix.DockerTestRunner.execute", execute)
    run = RunResult(status="completed", usages=[
        TokenUsage(input_tokens=100, output_tokens=20), TokenUsage(),
        TokenUsage(input_tokens=200, output_tokens=30),
    ])
    result = FixEvaluator(task, TaskConfig()).evaluate(
        PATCH if fixed else "", tmp_path / "output", run=run
    )
    # 隐藏评分落盘也复用同一份已知用量统计，不能再次覆盖成未知。
    assert result["usage"] == run.usage_metrics()
    assert result["usage"]["input_tokens"] == 300
    assert result["usage"]["unknown_attempts"] == 1
    saved = json.loads((tmp_path / "output/evaluation.json").read_text(encoding="utf-8"))
    assert saved["usage"] == result["usage"]
    assert result["resolved"] == fixed
    assert result["status"] == ("resolved" if fixed else "unresolved")
    assert (task / "repo/tests/test_code.py").read_text() == "assert True\n"
    assert (task / "repo/code.py").read_text() == "value = 0\n"
