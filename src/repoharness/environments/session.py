"""为任意工作任务管理按需环境；不读取数据集答案，也不调用模型。"""

import hashlib
import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from repoharness.environments.discovery import discover
from repoharness.environments.manager import EnvironmentManager
from repoharness.environments.schemas import EnvironmentError, EnvironmentHint
from repoharness.execution.base import TestRunner
from repoharness.execution.config import TaskConfig, TestEntry
from repoharness.execution.docker_cli import DockerCLI
from repoharness.execution.docker_runner import DockerTestRunner
from repoharness.execution.result import ExecutionResult
from repoharness.execution.selection import TestSelection, selected_entry
from repoharness.sessions.artifacts import write_json
from repoharness.tools.base import ToolError
from repoharness.workspaces.copy_workspace import TaskWorkspace, build_blob_manifest

EnvironmentObserver = Callable[[TaskConfig, dict[str, Any]], None]


class TaskEnvironment:
    """启动时只发现测试入口，真正执行代码时才准备镜像，任务内复用已就绪环境。"""

    def __init__(
        self,
        workspace: TaskWorkspace,
        config: TaskConfig,
        *,
        hint: EnvironmentHint | None = None,
        automatic: bool = True,
        cache: Path,
        cli_factory: Callable[[], DockerCLI],
    ) -> None:
        """固定工作区、环境提示和资源边界；构造阶段不接触 Docker 或网络。"""
        self.workspace = workspace
        self.config = config
        self.hint = hint or EnvironmentHint()
        self.automatic = automatic
        self.cache = cache
        self.cli_factory = cli_factory
        self.report = workspace.run_dir / "environment.json"
        self.on_change: EnvironmentObserver | None = None
        self.total_seconds = 0.0
        self.ready = False
        self.cache_hit = False
        self._prepared_signature: str | None = None
        self.discovery_error: str | None = None
        if automatic and not config.tests:
            try:
                plan = discover(workspace.path, self.hint)
                self.config = config.model_copy(
                    update={
                        "tests": {
                            "visible": TestEntry(
                                argv=tuple(plan.test_command),
                                timeout_seconds=config.test_timeout_seconds,
                            )
                        },
                    }
                )
            except (EnvironmentError, ValueError, OSError, ToolError) as error:
                # 静态阅读仍然可用；请求执行时再返回明确的环境发现失败。
                self.discovery_error = str(error)
        # 已指定可用镜像时，自动发现框架后即可复用；占位镜像和数据集提示仍需准备。
        self.requires_preparation = automatic and not (
            self.config.tests
            and "image" in config.model_fields_set
            and not config.image.endswith(":prepared")
            and hint is None
        )
        write_json(
            self.report,
            {
                "status": "not_requested",
                "automatic": automatic,
                "test_entries": list(self.config.tests),
                "discovery_error": self.discovery_error,
            },
        )
        self._requested_config = self.config.model_copy(deep=True)

    def _signature(self) -> str:
        """依赖声明变化会使已准备环境失效；普通生产代码修改不要求重建依赖镜像。"""
        names = {
            "pyproject.toml",
            "setup.py",
            "setup.cfg",
            "uv.lock",
            "poetry.lock",
            "Pipfile",
            "Pipfile.lock",
            ".python-version",
            "tox.ini",
            "Dockerfile",
            ".dockerignore",
            "package.json",
            "package-lock.json",
            "yarn.lock",
            "pnpm-lock.yaml",
            "go.mod",
            "go.sum",
            "Cargo.toml",
            "Cargo.lock",
            "Gemfile",
            "Gemfile.lock",
            "composer.json",
            "composer.lock",
        }
        manifest = build_blob_manifest(self.workspace.path)
        selected = {
            name: value
            for name, value in manifest.items()
            if Path(name).name in names
            or Path(name).name.startswith("requirements")
            or name.endswith((".Dockerfile", ".csproj", ".sln"))
        }
        return hashlib.sha256(json.dumps(selected, sort_keys=True).encode()).hexdigest()

    def _notify(self, status: str, **details: Any) -> None:
        """把实际环境状态交给记录器，调用方不需要向工作区同步日志上下文。"""
        if self.on_change is not None:
            self.on_change(
                self.config,
                {
                    "status": status,
                    "report": str(self.report),
                    "prepare_seconds": round(self.total_seconds, 3),
                    **details,
                },
            )

    def prepare(self) -> TaskConfig:
        """按需准备或复用环境；失败保留分类和工件，下一次调用可重新尝试。"""
        signature = self._signature() if self.requires_preparation else "provided"
        if self.ready and signature == self._prepared_signature:
            return self.config
        if not self.requires_preparation:
            self.ready = True
            self._prepared_signature = signature
            write_json(
                self.report,
                {
                    "status": "provided",
                    "image": self.config.image,
                    "test_entries": list(self.config.tests),
                },
            )
            self._notify("provided", image=self.config.image)
            return self.config
        started = time.monotonic()
        try:
            if not self.config.tests:
                raise EnvironmentError(
                    "environment_discovery_failed",
                    self.discovery_error or "无法确定测试入口",
                    str(self.report),
                )
            self._notify("preparing")
            prepared = EnvironmentManager(self.cache, self.cli_factory()).prepare(
                self.workspace,
                self._requested_config,
                self.hint,
            )
            if prepared.config.tests != self.config.tests:
                raise EnvironmentError(
                    "environment_contract_changed",
                    "环境准备不能更换已注册的测试入口",
                    str(self.report),
                )
            self.config = prepared.config
            self.cache_hit = prepared.cache_hit
            self.ready = True
            self._prepared_signature = signature
        except (EnvironmentError, ToolError, OSError, ValueError) as error:
            self.ready = False
            self.total_seconds += time.monotonic() - started
            code = getattr(
                error, "code", getattr(error, "error_type", "environment_preparation_failed")
            )
            details = (
                json.loads(self.report.read_text(encoding="utf-8")) if self.report.exists() else {}
            )
            details.update(status="failed", error_type=code)
            write_json(self.report, details)
            self._notify("failed", error_type=code)
            if isinstance(error, EnvironmentError):
                raise
            raise EnvironmentError(code, "环境准备失败", str(self.report)) from error
        except KeyboardInterrupt:
            self.total_seconds += time.monotonic() - started
            self._notify("interrupted")
            raise
        self.total_seconds += time.monotonic() - started
        self._notify("ready", image=self.config.image, cache_hit=self.cache_hit)
        return self.config


class EnvironmentTestRunner:
    """run_tests 与 submit_fix 共用此入口，第一次执行时准备环境，后续复用。"""

    def __init__(
        self,
        environment: TaskEnvironment,
        runner_factory: Callable[[TaskConfig], DockerTestRunner] | None = None,
    ) -> None:
        """工具 schema 始终使用固定入口，镜像名称在准备成功后才更新。"""
        self.environment = environment
        self.workspace = environment.workspace
        self.config = environment.config
        self._runner_factory = runner_factory or (
            lambda config: DockerTestRunner(self.workspace, config, environment.cli_factory())
        )
        self._runner: TestRunner | None = None

    def execute(
        self, entry_name: str, *, selection: TestSelection | None = None
    ) -> ExecutionResult:
        """按需准备后执行所选测试；环境失败也保留请求范围和结构化反馈。"""
        entry = self.config.tests.get(entry_name)
        if entry is None:
            raise ToolError("unknown_test_entry", "该测试入口未配置。")
        if selection is not None:
            entry = selected_entry(self.workspace.path, entry, selection)
        try:
            self.config = self.environment.prepare()
        except EnvironmentError as error:
            return ExecutionResult(
                entry=entry_name,
                argv=list(entry.argv),
                selection=selection.model_copy(deep=True) if selection is not None else None,
                ok=False,
                error_type=error.code,
                output=str(error),
                workspace_version=self.workspace.version(),
                report_path=str(self.environment.report),
            )
        if self._runner is None or self._runner.config != self.config:
            self._runner = self._runner_factory(self.config)
        if selection is None:
            return self._runner.execute(entry_name)
        return self._runner.execute(entry_name, selection=selection)
