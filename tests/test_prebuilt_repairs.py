"""验证官方镜像的定向依赖修复，不把未知任务失败当成环境问题自动掩盖。"""

import json
import subprocess
from pathlib import Path

import pytest

from repoharness.environments import container_setup
from repoharness.environments.discovery import discover
from repoharness.environments.manager import EnvironmentManager
from repoharness.environments.recipes import dockerfile
from repoharness.environments.schemas import EnvironmentHint
from repoharness.execution.config import TaskConfig
from repoharness.execution.docker_cli import DockerCLI
from repoharness.execution.result import ExecutionResult
from repoharness.workspaces.copy_workspace import create_workspace


@pytest.mark.parametrize("output,package", [
    ("ModuleNotFoundError: No module named 'pytest'", "pytest<7"),
    ("AttributeError: `np.Inf` was removed in the NumPy 2.0 release.", "numpy<2"),
    ("ERROR: No matching distribution found for setuptools-scm", "setuptools-scm<8"),
])
def test_known_prebuilt_errors_get_one_bounded_repair(tmp_path, output, package):
    """三种实测故障各产生一个明确修复，同一错误再次出现时停止重试。"""
    (tmp_path / "setup.py").write_text("setup(name='sample')", encoding="utf-8")
    plan = discover(tmp_path)
    original = list(plan.install_commands)
    assert EnvironmentManager._repair(plan, output, True)
    assert plan.repair_packages == [package]
    assert plan.install_commands == original
    assert not EnvironmentManager._repair(plan, output, True)
    recipe = dockerfile(plan, prebuilt=True)
    assert '"RUN"' not in recipe
    assert 'RUN ["python", "-I", "/opt/repoharness/container_setup.py"]' in recipe
    assert "COPY dependencies" not in recipe


def test_unknown_failure_never_changes_prebuilt_dependencies(tmp_path):
    """业务断言、任意模块名和未知导入错误不能触发联网安装。"""
    (tmp_path / "setup.py").write_text("setup(name='sample')", encoding="utf-8")
    plan = discover(tmp_path)
    for output in ("AssertionError", "No module named 'attacker_package'", "ImportError: unknown"):
        assert not EnvironmentManager._repair(plan, output, True)
    assert plan.repair_packages == []
    assert 'RUN ["python", "-I", "/opt/repoharness/container_setup.py"]' not in dockerfile(
        plan, prebuilt=True
    )


def test_build_repair_uses_runtime_interpreter_and_rejects_unknown_package(monkeypatch):
    """补包写入运行时选择的 Conda 环境；描述文件不能注入任意 pip 参数。"""
    plan = {"repair_packages": ["pytest<7"]}
    monkeypatch.setattr(Path, "read_text", lambda *a, **k: json.dumps(plan))
    monkeypatch.setattr(container_setup, "python_interpreter", lambda p: "/testbed/bin/python")
    commands = []
    monkeypatch.setattr(container_setup.subprocess, "run", lambda argv, **k: commands.append(argv))
    container_setup.repair_prebuilt()
    assert commands == [["/testbed/bin/python", "-m", "pip", "install", "pytest<7"]]
    plan["repair_packages"] = ["--target=/outside"]
    with pytest.raises(ValueError, match="允许列表"):
        container_setup.repair_prebuilt()
    assert len(commands) == 1


class PreparedCLI(DockerCLI):
    """模拟现有官方镜像，真正执行检查由测试替身给出，不需要本机 Docker。"""

    def __init__(self):
        self.prefix, self.wsl = ["docker"], False

    def mount_path(self, path):
        return str(path)

    def run(self, arguments, **kwargs):
        return subprocess.CompletedProcess(arguments, 0, "sha256:" + "a" * 64, "")


def test_failed_smoke_rebuilds_prebuilt_and_persists_repair(tmp_path, monkeypatch):
    """第一次缺 pytest，第二次修复通过；保存两次检查和最终修复计划。"""
    source = tmp_path / "source"
    source.mkdir()
    (source / "setup.py").write_text("setup(name='sample')", encoding="utf-8")
    workspace = create_workspace(source, tmp_path / "runs")
    manager = EnvironmentManager(tmp_path / "cache", PreparedCLI())
    builds = []

    def build(argv, log, timeout=None):
        """检查重建前后描述文件中只多了已知修复包。"""
        context = Path(argv[-1])
        builds.append(json.loads((context / "environment.json").read_text(encoding="utf-8")))
        return 0, "built"

    results = iter([False, True])

    def smoke(runner, entry):
        """模拟初次缺少框架，补包后导入成功。"""
        ok = next(results)
        return ExecutionResult(
            entry=entry, workspace_version=workspace.version(), ok=ok,
            output="ready" if ok else "No module named 'pytest'",
        )

    monkeypatch.setattr(manager, "_command", build)
    monkeypatch.setattr("repoharness.environments.manager.DockerTestRunner.execute", smoke)
    prepared = manager.prepare(
        workspace, TaskConfig(), EnvironmentHint(image="example/prebuilt:v1")
    )
    assert [b["repair_packages"] for b in builds] == [[], ["pytest<7"]]
    record = json.loads(prepared.report.read_text(encoding="utf-8"))
    assert record["status"] == "ready"
    assert record["plan"]["repair_packages"] == ["pytest<7"]
    assert [a["ok"] for a in record["attempts"] if a["phase"] == "validate"] == [False, True]
    assert workspace.original_unchanged()
