"""报告挂载是隔离边界的一部分：只开放专用目录，拒绝超限及缺失报告。"""

from pathlib import Path

import pytest
from pydantic import ValidationError
from repoharness.execution.config import TaskConfig
from repoharness.execution.docker_runner import DockerTestRunner
from repoharness.workspaces.copy_workspace import create_workspace
from tests.test_day03_execution import FakeCLI


@pytest.mark.parametrize("names", [("../escape.xml",), ("/report.xml",), ("a.xml", "a.xml")])
def test_report_names_cannot_escape_or_repeat(names):
    """配置不能把宿主其他文件暴露为容器可写目标。"""
    with pytest.raises(ValidationError):
        TaskConfig(reports=names)


@pytest.mark.parametrize(
    "size,expected",
    [(20, None), (2 * 1024 * 1024 + 1, "invalid_test_report"), (0, "missing_test_report")],
)
def test_reports_are_bounded_and_only_artifacts_mount_is_writable(
    tmp_path, monkeypatch, size, expected
):
    """仓库与命令始终只读，合法报告回传宿主，过大或未生成的报告不能算通过。"""
    source = tmp_path / "source"
    source.mkdir()
    (source / "code.py").write_text("pass")
    workspace = create_workspace(source, tmp_path / "runs")
    config = TaskConfig.model_validate(
        {"tests": {"check": {"argv": ["check"]}}, "reports": ["junit.xml"]}
    )
    cli = FakeCLI()
    runner = DockerTestRunner(workspace, config, cli)

    def attach(*args):
        """模拟容器写入本次报告目录，不能写原仓库和输入命令。"""
        if size:
            (workspace.run_dir / "tested-001-artifacts/junit.xml").write_bytes(b"x" * size)
        return "test output", False, False

    monkeypatch.setattr(runner, "_attach", attach)
    result = runner.execute("check")
    assert result.error_type == expected
    assert result.ok == (expected is None)
    if result.ok:
        assert Path(result.reports["junit.xml"]).stat().st_size == size
    arguments = next(call for call in cli.calls if call[0] == "create")
    mounts = [arguments[i + 1] for i, item in enumerate(arguments) if item == "--mount"]
    writable = [mount for mount in mounts if not mount.endswith(",readonly")]
    assert len(writable) == 1 and writable[0].endswith(",target=/reports")
    assert workspace.original_unchanged()
