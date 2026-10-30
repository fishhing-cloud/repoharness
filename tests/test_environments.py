"""离线验证环境发现、镜像优先级、缓存与失败隔离；模拟结果不代表真实镜像可用。"""

import io
import json
import subprocess
import zipfile
from pathlib import Path

import pytest
from pydantic import ValidationError

from repoharness.environments.discovery import discover, setup_metadata
from repoharness.environments.manager import EnvironmentManager
from repoharness.environments.schemas import EnvironmentError, EnvironmentHint
from repoharness.environments.sources import download_setup
from repoharness.execution.config import TaskConfig
from repoharness.execution.docker_cli import DockerCLI
from repoharness.execution.result import ExecutionResult
from repoharness.workspaces.copy_workspace import create_workspace


def python_repo(root):
    """构造能静态发现的历史 Python 项目，不执行其 setup.py。"""
    root.mkdir()
    (root / "setup.py").write_text(
        "from setuptools import setup\n"
        "setup(name='sample', python_requires='>=3.6,<3.10', "
        "classifiers=['Programming Language :: Python :: 3.7'], "
        "extras_require={'test': ['pytest']})\n",
        encoding="utf-8",
    )
    (root / "tests").mkdir()
    (root / "tests/test_sample.py").write_text("def test_ok(): assert True\n", encoding="utf-8")
    return root


def test_discovery_does_not_execute_setup_and_respects_python_range(tmp_path):
    """读取任意 setup.py 时不执行调用，也不把历史项目强行放到 Python3.12。"""
    root = python_repo(tmp_path / "source")
    text = (root / "setup.py").read_text(encoding="utf-8")
    marker = tmp_path / "should-not-exist"
    (root / "setup.py").write_text(
        text + f"open({str(marker)!r},'w').write('bad')\n", encoding="utf-8"
    )
    plan = discover(root)
    assert not marker.exists()
    assert plan.python_version == "3.9"
    assert ".[test]" in plan.install_commands[-1]


def test_node_manifest_takes_priority_over_auxiliary_python(tmp_path):
    """包含 Python 辅助脚本的 Node 项目仍按其主清单安装。"""
    (tmp_path / "package.json").write_text('{"scripts":{"test":"node test.js"}}', encoding="utf-8")
    (tmp_path / "helper.py").write_text("pass", encoding="utf-8")
    assert discover(tmp_path).language == "node"


def test_legacy_setup_kwargs_preserve_python_and_test_dependencies(tmp_path):
    """旧式 dict 与 **opts 不应丢失版本约束，也不能执行其中的动态表达式。"""
    text = (
        "CLASSIFIERS = ['Programming Language :: Python :: 3.9']\n"
        "opts = dict(name='sample', python_requires='>=3.6', classifiers=CLASSIFIERS, "
        "extras_require={'test': ['pytest']}, version=unknown_function())\n"
        "if __name__ == '__main__': setup(**opts)\n"
    )
    (tmp_path / "setup.py").write_text(text, encoding="utf-8")
    metadata = setup_metadata(text)
    assert metadata["version"] is None
    plan = discover(tmp_path)
    assert plan.python_version == "3.9"
    assert ".[test]" in plan.install_commands[-1]


def test_historical_python_311_project_does_not_default_to_312(tmp_path):
    """历史测试矩阵最高为 3.11 时，不擅自提升到未经声明的 3.12。"""
    (tmp_path / "setup.py").write_text(
        "setup(classifiers=['Programming Language :: Python :: 3.11'])",
        encoding="utf-8",
    )
    assert discover(tmp_path).python_version == "3.11"


def test_missing_pkg_resources_repairs_only_generated_environment(tmp_path):
    """兼容缺少 pkg_resources 的旧项目；不改项目源码，也不修改现成官方环境。"""
    (tmp_path / "setup.py").write_text("setup(name='sample')", encoding="utf-8")
    plan = discover(tmp_path)
    message = "ModuleNotFoundError: No module named 'pkg_resources'"
    assert not EnvironmentManager._repair(plan, message, True)
    assert EnvironmentManager._repair(plan, message, False)
    assert plan.install_commands[-1] == ["python", "-m", "pip", "install", "setuptools<69"]
    assert not EnvironmentManager._repair(plan, message, False)


def test_explicit_image_accepts_custom_project_and_commands(tmp_path):
    """没有通用清单的项目可使用明确镜像和固定测试入口，不伪装成已自动识别。"""
    plan = discover(tmp_path, EnvironmentHint(image="example/prepared:v1", test_command=["check"]))
    assert plan.language == "custom" and plan.test_command == ["check"]
    with pytest.raises(EnvironmentError, match="没有识别"):
        discover(tmp_path)


@pytest.mark.parametrize(
    "field,value",
    [("image", "--privileged"), ("project_root", "../outside"), ("base_commit", "main")],
)
def test_environment_hints_reject_unsafe_or_mutable_inputs(field, value):
    """环境提示不能变成 Docker 选项、路径越界或漂移的分支名。"""
    with pytest.raises(ValidationError):
        EnvironmentHint.model_validate({field: value})


class PreparationCLI(DockerCLI):
    """离线记录准备调用，只有模拟构建完成后才声明生成镜像存在。"""

    def __init__(self):
        self.prefix, self.wsl, self.calls = ["docker"], False, []
        self.built = False

    def mount_path(self, path):
        return str(path)

    def run(self, arguments, **kwargs):
        self.calls.append(arguments)
        code, output = 0, "linux"
        if arguments[:2] == ["image", "inspect"]:
            if arguments[2].startswith("repoharness-env:") and not self.built:
                code = 1
            else:
                output = "sha256:" + "a" * 64
        return subprocess.CompletedProcess(arguments, code, output, "")


def test_official_image_skips_setup_download_and_cache_skips_rebuild(tmp_path, monkeypatch):
    """已存在的官方镜像优先使用；同配置命中缓存，不再构建或执行检查。"""
    root = python_repo(tmp_path / "source")
    workspace = create_workspace(root, tmp_path / "runs")
    cli = PreparationCLI()
    manager = EnvironmentManager(tmp_path / "cache", cli)
    builds = []

    def command(argv, log, timeout=None):
        """记录构建输入，确保官方镜像只包一层入口，不重新安装依赖。"""
        builds.append(argv)
        cli.built = True
        recipe = Path(argv[-1], "Dockerfile").read_text(encoding="utf-8")
        assert "COPY dependencies" not in recipe
        assert "FROM repoharness-upstream:" in recipe
        return 0, "built"

    def forbidden_download(*args):
        raise AssertionError("镜像可用时不应下载环境提交")

    def check(runner, entry):
        # 官方镜像只核验运行时；不能因无关测试尝试下载额外数据而阻止任务启动。
        argv = runner.config.tests[entry].argv
        assert "--collect-only" not in argv
        assert "importlib.import_module" in argv[2]
        return ExecutionResult(entry=entry, argv=[], workspace_version=workspace.version(), ok=True)

    monkeypatch.setattr(manager, "_command", command)
    monkeypatch.setattr("repoharness.environments.manager.download_setup", forbidden_download)
    monkeypatch.setattr("repoharness.environments.manager.DockerTestRunner.execute", check)
    hint = EnvironmentHint(
        image="swebench/example:v1", repo="owner/name", environment_setup_commit="1" * 40
    )
    first = manager.prepare(workspace, TaskConfig(), hint)
    second = manager.prepare(workspace, TaskConfig(), hint)
    assert not first.cache_hit and second.cache_hit and len(builds) == 1
    report = json.loads(first.report.read_text(encoding="utf-8"))
    assert report["status"] == "ready" and report["cache_hit"]
    assert workspace.original_unchanged()


def test_prebuilt_environment_import_failure_is_not_ready(tmp_path, monkeypatch):
    """降低收集范围不等于跳过环境检查；包导入失败依然阻止 Agent 开始任务。"""
    workspace = create_workspace(python_repo(tmp_path / "source"), tmp_path / "runs")
    cli = PreparationCLI()
    manager = EnvironmentManager(tmp_path / "cache", cli)
    monkeypatch.setattr(manager, "_command", lambda *args: (0, "built"))
    monkeypatch.setattr(
        "repoharness.environments.manager.DockerTestRunner.execute",
        lambda *args: ExecutionResult(
            entry="environment-check", workspace_version=workspace.version(),
            ok=False, exit_code=1, error_type="tests_failed", output="ImportError: unavailable",
        ),
    )
    with pytest.raises(EnvironmentError) as captured:
        manager.prepare(workspace, TaskConfig(), EnvironmentHint(image="example/prepared:v1"))
    assert captured.value.code == "environment_validation_failed"
    assert not list((tmp_path / "cache").rglob("ready.json"))


def test_build_failure_is_saved_and_lock_released(tmp_path, monkeypatch):
    """失败保留错误类别和尝试记录，释放构建锁，不执行任务代码。"""
    workspace = create_workspace(python_repo(tmp_path / "source"), tmp_path / "runs")
    manager = EnvironmentManager(tmp_path / "cache", PreparationCLI())
    monkeypatch.setattr(manager, "_command", lambda *args: (1, "unknown build error"))
    with pytest.raises(EnvironmentError) as captured:
        manager.prepare(workspace, TaskConfig())
    assert captured.value.code == "environment_build_failed"
    record = json.loads((workspace.run_dir / "environment.json").read_text(encoding="utf-8"))
    assert record["status"] == "failed" and len(record["attempts"]) == 1
    assert not list((tmp_path / "cache").rglob("building.lock"))


def test_unavailable_image_uses_setup_commit_only_for_dependencies(tmp_path, monkeypatch):
    """镜像不可用时依赖来自环境快照，待修复源码仍来自原 base 副本。"""
    source = python_repo(tmp_path / "source")
    dependencies = python_repo(tmp_path / "dependencies")
    (source / "bug.py").write_bytes(b"value = 'base'\n")
    (dependencies / "bug.py").write_bytes(b"value = 'setup'\n")
    workspace = create_workspace(source, tmp_path / "runs")
    cli = PreparationCLI()
    run = cli.run

    def inspect(argv, **kwargs):
        if argv[:3] == ["image", "inspect", "swebench/unavailable:v1"]:
            return subprocess.CompletedProcess(argv, 1, "", "network unavailable")
        return run(argv, **kwargs)

    cli.run = inspect
    manager = EnvironmentManager(tmp_path / "cache", cli)
    downloaded = []

    def download(hint, cache):
        downloaded.append(hint.environment_setup_commit)
        return dependencies

    def command(argv, log, timeout=None):
        if argv[0] == "pull":
            return 1, "network timeout"
        context = Path(argv[-1])
        assert (context / "source/bug.py").read_bytes() == b"value = 'base'\n"
        assert (context / "dependencies/bug.py").read_bytes() == b"value = 'setup'\n"
        cli.built = True
        return 0, "built"

    monkeypatch.setattr(manager, "_command", command)
    monkeypatch.setattr("repoharness.environments.manager.download_setup", download)
    monkeypatch.setattr(
        "repoharness.environments.manager.DockerTestRunner.execute",
        lambda *a: ExecutionResult(entry="check", workspace_version=workspace.version(), ok=True),
    )
    prepared = manager.prepare(
        workspace,
        TaskConfig(),
        EnvironmentHint(
            image="swebench/unavailable:v1",
            repo="owner/repo",
            environment_setup_commit="b" * 40,
        ),
    )
    assert downloaded == ["b" * 40] and not prepared.cache_hit
    assert workspace.original_unchanged()


@pytest.mark.parametrize("filename", ["root/../../escape.py", "/absolute.py", "root/..\\escape.py"])
def test_environment_archive_rejects_path_traversal(tmp_path, monkeypatch, filename):
    """公开源码归档也视为不可信输入，不能通过路径写到缓存之外。"""
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as output:
        output.writestr(filename, "bad")
    monkeypatch.setattr(
        "repoharness.environments.sources.urlopen", lambda *a, **k: io.BytesIO(archive.getvalue())
    )
    with pytest.raises(EnvironmentError) as captured:
        download_setup(
            EnvironmentHint(repo="owner/repo", environment_setup_commit="a" * 40), tmp_path
        )
    assert captured.value.code == "unsafe_archive"
    assert not (tmp_path / "escape.py").exists()
