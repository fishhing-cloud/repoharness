"""准备并缓存环境：优先数据集镜像，失败后按固定环境提交或仓库配置隔离构建。"""

import hashlib
import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from repoharness.environments.discovery import discover
from repoharness.environments.process import run_logged
from repoharness.environments.recipes import dockerfile
from repoharness.environments.schemas import (
    EnvironmentError,
    EnvironmentHint,
    EnvironmentPlan,
)
from repoharness.environments.sources import download_setup
from repoharness.execution.config import TaskConfig, TestEntry
from repoharness.execution.docker_cli import DockerCLI
from repoharness.execution.docker_runner import DockerTestRunner
from repoharness.sessions.artifacts import write_json
from repoharness.workspaces.copy_workspace import TaskWorkspace, build_blob_manifest


@dataclass
class PreparedEnvironment:
    """返回已通过准备检查的配置；不会改变 Loop 或模型的决策能力。"""

    config: TaskConfig
    report: Path
    cache_hit: bool


def load_hint(path: Path | None) -> EnvironmentHint:
    """只加载显式环境字段，不读取评测答案；缺省时进入通用仓库发现。"""
    if path is None:
        return EnvironmentHint()
    if not path.is_file() or path.stat().st_size > 65536:
        raise EnvironmentError("invalid_environment_config", "环境配置必须是小于64 KiB的 JSON")
    return EnvironmentHint.model_validate_json(path.read_text(encoding="utf-8-sig"))


class EnvironmentManager:
    """将准备错误与任务错误分开；持久化计划、构建日志、诊断与缓存身份。"""

    def __init__(
        self,
        cache: Path,
        cli: DockerCLI | None = None,
        *,
        attempts: int = 3,
        timeout: int = 900,
    ) -> None:
        """共享缓存位于项目外；尝试次数和超时限制构建成本。"""
        self.cache = cache.resolve()
        self.cli = cli or DockerCLI()
        self.attempts = max(1, min(attempts, 5))
        self.timeout = timeout

    def _command(
        self, arguments: list[str], log: Path, timeout: int | None = None
    ) -> tuple[int, str]:
        """Docker 准备操作独立保存日志，参数数组不经过宿主 Shell。"""
        return run_logged(self.cli.prefix + arguments, log, timeout or self.timeout)

    def _build(
        self,
        arguments: list[str],
        log: Path,
        record: dict[str, Any],
        report: Path,
        *,
        phase: str,
        attempt: int = 1,
    ) -> tuple[int, str]:
        """构建前公开阶段与日志位置，失败和取消保留状态，旧式 builder 总是清理中间容器。"""
        step: dict[str, Any] = {
            "phase": phase,
            "attempt": attempt,
            "status": "running",
            "log": str(log),
            "timeout_seconds": self.timeout,
        }
        record["attempts"].append(step)
        write_json(report, record)
        try:
            code, output = self._command(["build", "--force-rm", *arguments], log)
            step.update(status="completed" if code == 0 else "failed", ok=code == 0)
            if code:
                step["output_tail"] = output[-3000:]
            return code, output
        except subprocess.TimeoutExpired:
            step.update(status="timeout", ok=False, error_type="environment_build_timeout")
            raise EnvironmentError(
                "environment_build_timeout",
                "镜像构建超时，查看日志确认依赖体积与下载进度",
                str(report),
            ) from None
        except KeyboardInterrupt:
            step.update(status="interrupted", ok=False, error_type="interrupted")
            raise
        finally:
            write_json(report, record)

    def _pull_image(
        self, image: str, directory: Path, record: dict[str, Any], report: Path
    ) -> tuple[int, str]:
        """仅对临时网络错误有限重试；逐次记录日志，镜像不存在或无权限时直接返回。"""
        code, output = 1, ""
        transient = (
            "timeout",
            "timed out",
            "deadline exceeded",
            "connection reset",
            "unexpected eof",
            "temporary failure",
            "too many requests",
            "toomanyrequests",
            "connection refused",
            "connection aborted",
            "network is unreachable",
        )
        for attempt in range(1, self.attempts + 1):
            log = directory / f"pull-{attempt:02d}.log"
            step: dict[str, Any] = {
                "phase": "pull",
                "image": image,
                "attempt": attempt,
                "status": "running",
                "log": str(log),
                "timeout_seconds": max(1, self.timeout // self.attempts),
            }
            record["attempts"].append(step)
            write_json(report, record)
            timed_out = False
            try:
                code, output = self._command(["pull", image], log, step["timeout_seconds"])
            except subprocess.TimeoutExpired:
                timed_out, code, output = True, 1, "官方镜像拉取超时"
                # 客户端超时后镜像可能刚完成注册，先核对，避免重复下载。
                available = self.cli.run(
                    ["image", "inspect", image, "--format", "{{.Id}}"], check=False
                )
                if available.returncode == 0:
                    code = 0
            step.update(
                status="completed" if code == 0 else "failed",
                ok=code == 0,
                timed_out=timed_out,
                error_type=None
                if code == 0
                else ("image_pull_timeout" if timed_out else "image_pull_failed"),
            )
            write_json(report, record)
            if code == 0 or not (timed_out or any(x in output.lower() for x in transient)):
                break
        return code, output

    def prepare(
        self,
        workspace: TaskWorkspace,
        config: TaskConfig,
        hint: EnvironmentHint | None = None,
    ) -> PreparedEnvironment:
        """由公共环境服务按需调用；准备完成后，实际测试在禁网容器内执行。"""
        hint = hint or EnvironmentHint()
        self.cache.mkdir(parents=True, exist_ok=True)
        report = workspace.run_dir / "environment.json"
        started = time.monotonic()
        record: dict[str, Any] = {
            "status": "preparing",
            "hint": hint.model_dump(),
            "attempts": [],
            "cache_hit": False,
        }
        write_json(report, record)
        lock: Path | None = None
        try:
            self.cli.run(["info", "--format", "{{.OSType}}"])
            # 代码快照始终是 base_commit；依赖发现可使用独立环境提交。
            dependency_root = workspace.path
            if hint.environment_setup_commit and not hint.image:
                dependency_root = download_setup(hint, self.cache) or dependency_root
            discovery_hint = hint
            if hint.test_command is None and config.tests:
                discovery_hint = hint.model_copy(
                    update={"test_command": list(next(iter(config.tests.values())).argv)}
                )
            plan = discover(dependency_root, discovery_hint)
            project = Path(__file__).resolve().parents[3]
            key_data = {
                "source": build_blob_manifest(workspace.path),
                "hint": hint.model_dump(),
                "execution": config.model_dump(mode="json"),
                "plan": plan.model_dump(),
                "entry": (project / "docker/container_entry.py").read_text(encoding="utf-8"),
                "recipe": Path(__file__).with_name("recipes.py").read_text(encoding="utf-8"),
                "runtime": Path(__file__)
                .with_name("container_setup.py")
                .read_text(encoding="utf-8"),
            }
            key = hashlib.sha256(json.dumps(key_data, sort_keys=True).encode()).hexdigest()[:24]
            directory = self.cache / key
            directory.mkdir(exist_ok=True)
            image = "repoharness-env:" + key
            ready = directory / "ready.json"
            record.update(
                fingerprint=key,
                image=image,
                plan=plan.model_dump(),
                cache_directory=str(directory),
            )
            if ready.is_file():
                existing = self.cli.run(
                    ["image", "inspect", image, "--format", "{{.Id}}"], check=False
                )
                saved = json.loads(ready.read_text(encoding="utf-8"))
                if existing.returncode == 0 and existing.stdout.strip() == saved["image_id"]:
                    prepared = TaskConfig.model_validate(saved["config"])
                    record.update(status="ready", cache_hit=True, image_id=saved["image_id"])
                    return PreparedEnvironment(prepared, report, True)
            lock = directory / "building.lock"
            try:
                with lock.open("x", encoding="utf-8") as stream:
                    stream.write(str(os.getpid()))
            except FileExistsError:
                lock = None
                raise EnvironmentError(
                    "environment_busy", "同一环境正在准备，请稍后重试", str(report)
                ) from None
            prebuilt = False
            if hint.image:
                inspected = self.cli.run(
                    ["image", "inspect", hint.image, "--format", "{{.Id}}"], check=False
                )
                if inspected.returncode:
                    code, output = self._pull_image(hint.image, directory, record, report)
                else:
                    code, output = 0, ""
                    record["attempts"].append(
                        {"phase": "pull", "image": hint.image, "ok": True, "cache_hit": True}
                    )
                if code == 0:
                    # 固定本地标签指向实际 ID，避免 FROM sha256:... 被当成远程仓库名。
                    parent = self.cli.run(
                        ["image", "inspect", hint.image, "--format", "{{.Id}}"]
                    ).stdout.strip()
                    plan.base_image = "repoharness-upstream:" + parent.removeprefix("sha256:")[:24]
                    self.cli.run(["image", "tag", parent, plan.base_image])
                    prebuilt = True
                    record["upstream_image_id"] = parent
                elif hint.environment_setup_commit:
                    record["upstream_unavailable"] = True
                    record["upstream_error"] = output[-2000:]
                    step: dict[str, Any] = {"phase": "setup_source", "status": "running"}
                    record["attempts"].append(step)
                    write_json(report, record)
                    try:
                        dependency_root = download_setup(hint, self.cache) or workspace.path
                    except EnvironmentError as error:
                        step.update(status="failed", ok=False, error_type=error.code)
                        raise
                    step.update(status="completed", ok=True)
                    plan = discover(dependency_root, discovery_hint)
                else:
                    record["upstream_unavailable"] = True
                    record["upstream_error"] = output[-2000:]
            if (
                not prebuilt
                and hint.use_repository_dockerfile
                and plan.evidence.get("repository_dockerfile")
            ):
                # 使用经过副本过滤的完整构建上下文，绝不把真实 .env 或 Git 目录发送给 Docker。
                repository_context = directory / "repository-context"
                shutil.copytree(workspace.path, repository_context, dirs_exist_ok=True)
                repository_image = "repoharness-repository:" + key
                repository_file = repository_context / plan.project_root / "Dockerfile"
                code, output = self._build(
                    [
                        "-f",
                        self.cli.mount_path(repository_file),
                        "-t",
                        repository_image,
                        self.cli.mount_path(repository_context),
                    ],
                    directory / "repository-build.log",
                    record,
                    report,
                    phase="repository_dockerfile",
                )
                if code == 0:
                    plan.base_image, prebuilt = repository_image, True
                    record["repository_image"] = repository_image
                else:
                    plan.warnings.append("仓库 Dockerfile 构建失败，继续使用环境清单生成方案")
            if plan.unresolved:
                raise EnvironmentError(
                    "unresolved_environment", "；".join(plan.unresolved), str(report)
                )
            context = directory / "context"
            context.mkdir(exist_ok=True)
            shutil.copyfile(project / "docker/container_entry.py", context / "container_entry.py")
            shutil.copyfile(
                Path(__file__).with_name("container_setup.py"),
                context / "container_setup.py",
            )
            if not prebuilt:
                shutil.copytree(workspace.path, context / "source", dirs_exist_ok=True)
                # setup 快照也通过工作区扫描规则过滤真实 .env、链接及 Git。
                for name in build_blob_manifest(dependency_root):
                    target = context / "dependencies" / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(dependency_root / name, target)
            for attempt in range(1, self.attempts + 1):
                runtime = plan.model_dump()
                if prebuilt:
                    # SWE-bench 传统镜像的依赖通常位于 testbed Conda 环境。
                    runtime["interpreter_candidates"] = [
                        "/opt/miniconda3/envs/testbed/bin/python",
                        "/opt/conda/envs/testbed/bin/python",
                        "/usr/local/bin/python",
                    ]
                write_json(context / "environment.json", runtime)
                (context / "Dockerfile").write_text(
                    dockerfile(plan, prebuilt=prebuilt), encoding="utf-8"
                )
                log = directory / f"build-{attempt:02d}.log"
                code, output = self._build(
                    ["-t", image, self.cli.mount_path(context)],
                    log,
                    record,
                    report,
                    phase="build",
                    attempt=attempt,
                )
                if code:
                    if not self._repair(plan, output, prebuilt):
                        raise EnvironmentError(
                            "environment_build_failed",
                            "镜像构建失败，详见构建日志",
                            str(report),
                        )
                    continue
                tests = config.tests or {
                    "visible": TestEntry(
                        argv=tuple(plan.test_command), timeout_seconds=config.test_timeout_seconds
                    )
                }
                prepared = config.model_copy(
                    update={
                        "image": image,
                        "tests": tests,
                        "work_mb": max(config.work_mb, 512),
                    }
                )
                probe_command = plan.collect_command or [
                    plan.test_command[0],
                    "--version",
                ]
                if prebuilt and plan.language == "python":
                    # 官方镜像不保证全仓库的可选测试数据齐全；先核验绑定源码和基础运行时。
                    # 具体测试仍由 run_tests / 独立评分器真实执行，失败不会被当作通过。
                    probe_command = [
                        "python",
                        "-c",
                        "import importlib,sys; "
                        "[importlib.import_module(name) for name in sys.argv[1:]]; "
                        "import pytest; print('Repository imports and pytest are ready')",
                        *plan.package_modules,
                    ]
                probe = prepared.model_copy(
                    update={
                        "tests": {
                            "environment-check": TestEntry(
                                argv=tuple(probe_command), timeout_seconds=120
                            )
                        }
                    }
                )
                result = DockerTestRunner(workspace, probe, self.cli).execute("environment-check")
                record["attempts"].append(
                    {
                        "phase": "validate",
                        "scope": "runtime_smoke" if prebuilt else "test_collection",
                        "attempt": attempt,
                        "ok": result.ok,
                        "result": result.model_dump(mode="json"),
                    }
                )
                if result.ok and not (
                    plan.language == "python" and "no tests collected" in result.output.lower()
                ):
                    image_id = self.cli.run(
                        ["image", "inspect", image, "--format", "{{.Id}}"]
                    ).stdout.strip()
                    record.update(status="ready", image_id=image_id, plan=plan.model_dump())
                    write_json(
                        ready,
                        {
                            "image_id": image_id,
                            "config": prepared.model_dump(mode="json"),
                            "plan": plan.model_dump(),
                        },
                    )
                    return PreparedEnvironment(prepared, report, False)
                if not self._repair(plan, result.output, prebuilt):
                    raise EnvironmentError(
                        "environment_validation_failed",
                        "测试环境检查未通过",
                        str(report),
                    )
                # 保存明确的修复计划；下次构建只应用诊断出的最小依赖补丁。
                record["plan"] = plan.model_dump()
            raise EnvironmentError("environment_attempt_limit", "环境自动修正达到上限", str(report))
        except KeyboardInterrupt:
            record.update(status="interrupted", error_type="interrupted")
            raise
        except Exception as error:
            record.update(status="failed", error_type=getattr(error, "code", type(error).__name__))
            if isinstance(error, EnvironmentError):
                raise
            raise EnvironmentError(
                "environment_preparation_failed",
                "环境准备失败；检查网络、Docker及日志",
                str(report),
            ) from error
        finally:
            record["elapsed_seconds"] = round(time.monotonic() - started, 3)
            write_json(report, record)
            if lock is not None:
                lock.unlink(missing_ok=True)

    @staticmethod
    def _repair(plan: EnvironmentPlan, output: str, prebuilt: bool) -> bool:
        """只作可解释的依赖修正，不让模型或日志文本成为任意构建命令。"""
        if prebuilt:
            if plan.language != "python":
                return False
            repairs = {
                "No module named 'pytest'": "pytest<7",
                "`np.Inf` was removed in the NumPy 2.0 release": "numpy<2",
                "No matching distribution found for setuptools-scm": "setuptools-scm<8",
                "No module named 'setuptools_scm'": "setuptools-scm<8",
            }
            for marker, package in repairs.items():
                if marker in output and package not in plan.repair_packages:
                    plan.repair_packages.append(package)
                    return True
            return False
        packages = {
            "libpq-fe.h": "libpq-dev",
            "jpeglib.h": "libjpeg-dev",
            "ffi.h": "libffi-dev",
            "libxml/xmlversion.h": "libxml2-dev",
            "openssl/ssl.h": "libssl-dev",
        }
        for marker, package in packages.items():
            if marker in output and package not in plan.system_packages:
                plan.system_packages.extend([package, "build-essential"])
                plan.system_packages = sorted(set(plan.system_packages))
                return True
        aliases = {
            "pkg_resources": "setuptools<69",
            "yaml": "PyYAML",
            "dateutil": "python-dateutil",
            "PIL": "Pillow",
            "numpy": "numpy<2",
            "simplejson": "simplejson",
            "pytz": "pytz",
            "packaging": "packaging",
        }
        for module, package in aliases.items():
            if f"No module named '{module}'" in output:
                command = ["python", "-m", "pip", "install", package]
                if command not in plan.install_commands:
                    plan.install_commands.append(command)
                    return True
        return False
