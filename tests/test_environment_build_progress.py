"""不安装依赖：验证锁文件优先、构建进度落盘与超时分类。"""

import json
import subprocess
import sys
import threading
import time

import pytest

from repoharness.environments.discovery import discover
from repoharness.environments.manager import EnvironmentManager
from repoharness.environments.process import run_logged
from repoharness.environments.recipes import dockerfile
from repoharness.environments.schemas import EnvironmentError


def test_uv_lock_precedes_project_and_no_duplicate_install(tmp_path):
    """大型项目只安装一次锁定依赖，开发组并入导出，项目自身使用 --no-deps。"""
    (tmp_path / "pyproject.toml").write_text(
        """[project]
name="example"
version="0.1"
dependencies=["sentence-transformers>=3"]
[dependency-groups]
dev=["pytest>=8"]
""",
        encoding="utf-8",
    )
    (tmp_path / "uv.lock").write_text("version = 1\n")
    plan = discover(tmp_path)
    export = next(i for i, c in enumerate(plan.install_commands) if c[:2] == ["uv", "export"])
    install = next(
        i
        for i, c in enumerate(plan.install_commands)
        if "/tmp/requirements.lock" in c and c[0] == "python"
    )
    project = next(i for i, c in enumerate(plan.install_commands) if c[-1] == ".")
    assert export < install < project
    assert "--no-deps" in plan.install_commands[project]
    assert "--group" in plan.install_commands[export]
    assert not any(c[-1] == "pytest>=8" for c in plan.install_commands)
    assert plan.warnings and plan.evidence["dependency_strategy"] == "uv_lock_first"
    assert "PIP_NO_CACHE_DIR=1 UV_NO_CACHE=1" in dockerfile(plan)


@pytest.mark.parametrize(
    "error,expected",
    [(subprocess.TimeoutExpired(["docker"], 1), "timeout"), (KeyboardInterrupt(), "interrupted")],
)
def test_build_running_step_persisted_before_wait(tmp_path, monkeypatch, error, expected):
    """进入阻塞构建前已有日志位置，取消/超时也能看见失败阶段。"""
    manager = EnvironmentManager(tmp_path / "cache")
    report = tmp_path / "environment.json"
    record = {"attempts": []}

    def command(args, log, timeout=None):
        current = json.loads(report.read_text(encoding="utf-8"))["attempts"][0]
        assert current["status"] == "running" and current["log"] == str(log)
        assert args[:2] == ["build", "--force-rm"]
        raise error

    monkeypatch.setattr(manager, "_command", command)
    with pytest.raises((EnvironmentError, KeyboardInterrupt)):
        manager._build(["-t", "offline"], tmp_path / "build.log", record, report, phase="build")
    assert json.loads(report.read_text(encoding="utf-8"))["attempts"][0]["status"] == expected


def test_small_log_chunk_visible_before_process_finishes(tmp_path):
    """少量输出无需填满读取缓冲即可见；只运行本地测试脚本，不触及 Docker 或安装。"""
    log, release = tmp_path / "build.log", tmp_path / "release"
    code = (
        "import pathlib,time; print('small-progress',flush=True); "
        f"p=pathlib.Path({str(release)!r});\n"
        "while not p.exists(): time.sleep(0.02)\n"
    )
    results = []

    def execute():
        """后台运行以便主线程检查实时日志。"""
        results.append(run_logged([sys.executable, "-c", code], log, 15))

    worker = threading.Thread(target=execute)
    worker.start()
    try:
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline and (not log.exists() or log.stat().st_size == 0):
            time.sleep(0.05)
        assert "small-progress" in log.read_text(encoding="utf-8")
        assert worker.is_alive()
    finally:
        release.touch()
        worker.join(timeout=10)
    assert results[0][0] == 0
