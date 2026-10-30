"""可信容器启动辅助；只在容器临时副本中安装项目和连接只读依赖缓存。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any


def python_interpreter(plan: dict[str, Any]) -> str:
    """构建补依赖和测试运行共用解释器，避免装到镜像的另一套 Python 中。"""
    return next(
        (item for item in plan.get("interpreter_candidates", []) if Path(item).is_file()),
        plan.get("interpreter") or shutil.which("python") or "python3",
    )


def repair_prebuilt() -> None:
    """仅供镜像构建调用；安装白名单修复包，测试容器不会调用此联网步骤。"""
    plan = json.loads(Path("/opt/repoharness/environment.json").read_text(encoding="utf-8"))
    packages = plan.get("repair_packages", [])
    allowed = {"pytest<7", "numpy<2", "setuptools-scm<8"}
    if not packages or any(package not in allowed for package in packages):
        raise ValueError("预构建镜像修复包不在允许列表中")
    subprocess.run(
        [python_interpreter(plan), "-m", "pip", "install", *packages], check=True
    )


def prepare_runtime(
    root: Path, plan: dict[str, Any], environment: dict[str, str]
) -> tuple[Path, dict[str, str]]:
    """绑定当前副本源码；所有写操作位于容器的 /work 或 /tmp。"""
    project = (root / plan.get("project_root", ".")).resolve()
    if (
        os.path.commonpath([str(project), str(root.resolve())]) != str(root.resolve())
        or not project.is_dir()
    ):
        raise ValueError("容器项目目录越界或不存在")
    language = plan["language"]
    if language == "python":
        interpreter = python_interpreter(plan)
        environment["PATH"] = str(Path(interpreter).parent) + os.pathsep + environment["PATH"]
        venv = Path("/work/venv")
        subprocess.run(
            [interpreter, "-m", "venv", "--system-site-packages", str(venv)],
            check=True,
            env=environment,
        )
        environment["PATH"] = str(venv / "bin") + os.pathsep + environment["PATH"]
        environment["VIRTUAL_ENV"] = str(venv)
        environment["PYTHONPATH"] = os.pathsep.join(
            str(project / name) for name in plan.get("python_paths", ["src", "."])
        )
        environment["PIP_NO_INDEX"] = "1"
        environment["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
        if (
            "setuptools-scm<8" in plan.get("repair_packages", [])
            and not (project / ".git").exists()
        ):
            # 副本不携带 Git；沿用镜像的项目版本，避免构建后端读取缺失的历史。
            probe_version = (
                "import importlib.metadata as m,sys; versions=[]; "
                "\nfor name in sys.argv[1:]:\n"
                " try: versions.append(m.version(name))\n"
                " except m.PackageNotFoundError: pass\n"
                "print(versions[0] if versions else '')"
            )
            version = subprocess.run(
                [interpreter, "-c", probe_version, *plan.get("package_modules", [])],
                capture_output=True, text=True, check=True, env=environment,
            ).stdout.strip()
            if version:
                environment["SETUPTOOLS_SCM_PRETEND_VERSION"] = version
        if plan.get("install_project"):
            subprocess.run(
                [
                    str(venv / "bin/python"),
                    "-m",
                    "pip",
                    "install",
                    "--no-deps",
                    "--no-build-isolation",
                    "--use-pep517",
                    "--no-index",
                    "-e",
                    str(project),
                ],
                check=True,
                cwd=project,
                env=environment,
            )
        # 子解释器核验导入位置，防止错误地测试镜像中的 /opt/source 或 /testbed 旧代码。
        modules = plan.get("package_modules", [])
        probe = (
            "import importlib.util,json,pathlib,sys,os; "
            "root=pathlib.Path(sys.argv[1]).resolve(); "
            "names=json.loads(sys.argv[2]); "
            "origins=[importlib.util.find_spec(n) for n in names]; "
            "bad=[n for n,s in zip(names,origins) if not s or (s.origin and "
            "os.path.commonpath([str(pathlib.Path(s.origin).resolve()),str(root)]) != str(root))]; "
            "assert not bad, 'Source import escaped current workspace: '+repr(bad)"
        )
        subprocess.run(
            [str(venv / "bin/python"), "-c", probe, str(project), json.dumps(modules)],
            check=True,
            cwd=project,
            env=environment,
        )
    elif language == "node":
        for name in ("node_modules", ".yarn"):
            cached = Path("/opt/source") / name
            target = project / name
            if cached.exists() and not target.exists():
                target.symlink_to(cached, target_is_directory=True)
        environment.update(HOME="/tmp", npm_config_cache="/tmp/npm-cache")
    elif language == "go":
        environment.update(
            GOMODCACHE="/opt/go/pkg/mod",
            GOCACHE="/work/go-build",
            GOPROXY="off",
            GOSUMDB="off",
            GOFLAGS="-mod=readonly",
        )
    elif language == "rust":
        environment.update(
            CARGO_HOME="/opt/cargo",
            CARGO_TARGET_DIR="/work/cargo-target",
            CARGO_NET_OFFLINE="true",
        )
    elif language in {"maven", "gradle"}:
        cache = "m2" if language == "maven" else "gradle"
        target = Path("/tmp") / ("." + cache)
        source = Path("/opt/cache") / cache
        if source.exists():
            shutil.copytree(source, target, dirs_exist_ok=True)
        environment["GRADLE_USER_HOME"] = "/tmp/.gradle"
    elif language == "dotnet":
        environment.update(NUGET_PACKAGES="/opt/nuget", DOTNET_CLI_HOME="/tmp")
    elif language == "ruby":
        environment.update(GEM_HOME="/usr/local/bundle", BUNDLE_PATH="/usr/local/bundle")
    elif language == "php":
        cached = Path("/opt/source/vendor")
        if cached.exists() and not (project / "vendor").exists():
            (project / "vendor").symlink_to(cached, target_is_directory=True)
        environment["COMPOSER_HOME"] = "/tmp/composer"
    environment.update(TMPDIR="/tmp", HOME="/tmp")
    return project, environment


if __name__ == "__main__":
    repair_prebuilt()
