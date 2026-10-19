"""显式开启的真实 Docker 限额测试；默认离线回归不要求机器安装 Docker。"""

import os

import pytest

from repoharness.execution.config import TaskConfig
from repoharness.execution.docker_runner import DockerTestRunner
from repoharness.workspaces.copy_workspace import create_workspace

pytestmark = pytest.mark.skipif(
    os.environ.get("REPOHARNESS_RUN_DOCKER_TESTS") != "1",
    reason="显式设置 REPOHARNESS_RUN_DOCKER_TESTS=1 才运行真实 Docker 集成验收",
)


@pytest.mark.parametrize(
    "case, command, timeout, expected",
    [
        ("timeout", "import time; time.sleep(60)", 1, "test_timeout"),
        ("memory", "a = bytearray(256 * 1024 * 1024); print(len(a))", 20, "test_oom"),
        ("output", "print('x' * 300000)", 20, None),
    ],
)
def test_real_container_limits_and_cleanup(tmp_path, case, command, timeout, expected):
    """真实触发超时、OOM 和大量输出，检查结果分类、原目录保留和容器清理。"""
    source = tmp_path / "source"
    source.mkdir()
    (source / "marker.txt").write_text("original", encoding="utf-8")
    task = create_workspace(source, tmp_path / "runs")
    config = TaskConfig.model_validate(
        {
            "memory_mb": 128,
            "tests": {
                "probe": {"argv": ["python", "-c", command], "timeout_seconds": timeout},
            },
        }
    )
    runner = DockerTestRunner(task, config)
    result = runner.execute("probe")
    assert result.error_type == expected, result.model_dump_json()
    assert result.ok == (expected is None)
    assert result.isolation["Memory"] == 128 * 1024 * 1024
    assert result.isolation["NetworkMode"] == "none"
    assert result.isolation["ReadonlyRootfs"] is True
    assert task.original_unchanged()
    if case == "output":
        assert result.output_truncated and len(result.output.encode("utf-8")) <= 64000
    remaining = runner.cli.run(
        ["ps", "-aq", "--filter", "id=" + result.container_id]
    ).stdout.strip()
    assert remaining == ""
