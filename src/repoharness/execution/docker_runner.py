"""仅在受限容器执行测试，保存版本化结果，并在结束、超时或取消时清理容器。"""

import json
import subprocess
import threading
from pathlib import Path
from uuid import uuid4

from repoharness.execution.config import TaskConfig
from repoharness.execution.docker_cli import DockerCLI
from repoharness.execution.output import OUTPUT_BYTES, OutputCapture
from repoharness.execution.result import ExecutionResult
from repoharness.execution.selection import TestSelection, selected_entry
from repoharness.tools.base import ToolError
from repoharness.workspaces.copy_workspace import TaskWorkspace


class DockerTestRunner:
    """以只读挂载输入、容器内临时副本的方式运行固定入口，原仓库永不挂载。"""

    def __init__(
        self, workspace: TaskWorkspace, config: TaskConfig, cli: DockerCLI | None = None,
        *, capture_full_output: bool = False,
    ) -> None:
        """绑定本任务的副本和可信配置，后端仅由应用或测试代码注入。"""
        self.workspace = workspace
        self.config = config
        self.cli = cli or DockerCLI()
        self.capture_full_output = capture_full_output
        self._log_path: Path | None = None
        self._capture: OutputCapture | None = None

    def create_arguments(
        self, name: str, image_id: str, spec_path: str, reports_path: str | None = None
    ) -> list[str]:
        """集中构造容器约束；只有任务副本和本次命令配置以只读方式挂载。"""
        arguments = [
            "create",
            "--name",
            name,
            "--label",
            "repoharness.task=" + self.workspace.run_dir.name,
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--user=65534:65534",
            "--memory=" + str(self.config.memory_mb) + "m",
            "--memory-swap=" + str(self.config.memory_mb) + "m",
            "--cpus=" + str(self.config.cpus),
            "--pids-limit=" + str(self.config.pids_limit),
            "--ulimit=nofile=256:256",
            "--log-driver=none",
            "--tmpfs=/tmp:rw,nosuid,nodev,size=64m,mode=1777",
            f"--tmpfs=/work:rw,nosuid,nodev,size={self.config.work_mb}m,mode=1777",
            "--mount",
            "type=bind,source="
            + self.cli.mount_path(self.workspace.path)
            + ",target=/input,readonly",
            "--mount",
            "type=bind,source=" + spec_path + ",target=/control/spec.json,readonly",
            "--entrypoint=python",
            image_id,
            "-I",
            "/opt/repoharness/container_entry.py",
        ]
        if reports_path is not None:
            # 仅评测请求报告时增加专用写入目录，绝不把仓库或可信配置改为可写挂载。
            arguments[1:1] = ["--mount", "type=bind,source=" + reports_path + ",target=/reports"]
        return arguments

    def _attach(self, name: str, timeout: int) -> tuple[str, bool, bool]:
        """有限内存读取容器输出；超时先杀容器，再结束本地附着进程。"""
        process = subprocess.Popen(
            self.cli.prefix + ["start", "--attach", name],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            shell=False,
        )
        capture = OutputCapture(self._log_path)
        self._capture = capture

        def consume() -> None:
            """读取线程把原始字节流交给有界输出捕获器。"""
            assert process.stdout is not None
            capture.consume(process.stdout)

        reader = threading.Thread(target=consume, daemon=True)
        reader.start()
        timed_out = False
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            try:
                self.cli.run(["kill", name], check=False)
            finally:
                process.kill()
                process.wait(timeout=10)
        except KeyboardInterrupt:
            try:
                self.cli.run(["kill", name], check=False)
            finally:
                process.kill()
                process.wait(timeout=10)
            raise
        finally:
            reader.join(timeout=5)
            if reader.is_alive():
                capture.error = ValueError("输出读取线程未正常结束")
            if process.stdout is not None:
                process.stdout.close()
        return capture.preview(), capture.total > OUTPUT_BYTES, timed_out

    def execute(
        self, entry_name: str, *, selection: TestSelection | None = None
    ) -> ExecutionResult:
        """按可信入口执行；结构化目标只能改变测试范围，保留隔离、版本绑定和工件。"""
        entry = self.config.tests.get(entry_name)
        if entry is None:
            raise ToolError("unknown_test_entry", "该测试入口未配置。")
        if selection is not None:
            entry = selected_entry(self.workspace.path, entry, selection)
        version = self.workspace.version()
        result = ExecutionResult(
            entry=entry_name,
            argv=list(entry.argv),
            selection=selection.model_copy(deep=True) if selection is not None else None,
            workspace_version=version,
        )
        # 工件按任务内序号命名；容器仍使用全局唯一名称，避免不同任务冲突。
        name = "repoharness-" + uuid4().hex
        number = 1
        for previous in self.workspace.run_dir.glob("tested-*.json"):
            suffix = previous.stem.removeprefix("tested-")
            if suffix.isdecimal():
                number = max(number, int(suffix) + 1)
        while True:
            report = self.workspace.run_dir / f"tested-{number:03d}.json"
            result.report_path = str(report)
            try:
                # 独占创建，已有记录不会被覆盖；执行前即保存容器要读取的 argv。
                with report.open("x", encoding="utf-8") as stream:
                    stream.write(result.model_dump_json(indent=2))
                break
            except FileExistsError:
                number += 1
        self._capture = None
        self._log_path = report.with_suffix(".log") if self.capture_full_output else None
        creation_attempted = False
        artifacts = report.with_name(report.stem + "-artifacts")
        try:
            try:
                self.cli.run(["info", "--format", "{{.OSType}}"])
            except ToolError as error:
                raise ToolError(
                    "docker_unavailable", "Docker 未就绪，测试没有执行；不会在宿主机重跑。"
                ) from error
            try:
                result.image_id = self.cli.run(
                    ["image", "inspect", self.config.image, "--format", "{{.Id}}"]
                ).stdout.strip()
            except ToolError as error:
                raise ToolError(
                    "image_unavailable", "测试镜像不存在，请先构建可信镜像；任务中不会联网拉取。"
                ) from error
            # 同一份工件只读挂载为容器入口需要的 spec.json，不再另写 -spec 文件。
            reports_path = None
            if self.config.reports:
                artifacts.mkdir()
                reports_path = self.cli.mount_path(artifacts)
            args = self.create_arguments(
                name, result.image_id, self.cli.mount_path(report), reports_path
            )
            creation_attempted = True
            result.container_id = self.cli.run(args).stdout.strip()
            result.output, result.output_truncated, result.timed_out = self._attach(
                name, entry.timeout_seconds
            )
            if self._capture is not None and self._capture.error is not None:
                raise ToolError(
                    "output_persistence_failed",
                    "测试输出保存或读取失败，不能证明测试完整执行。",
                )
            inspection = json.loads(self.cli.run(["inspect", name]).stdout)[0]
            state, host = inspection["State"], inspection["HostConfig"]
            result.exit_code = state["ExitCode"]
            result.isolation = {
                key: host.get(key)
                for key in (
                    "NetworkMode",
                    "ReadonlyRootfs",
                    "CapDrop",
                    "SecurityOpt",
                    "Memory",
                    "NanoCpus",
                    "PidsLimit",
                    "Privileged",
                )
            }
            result.isolation["mounts"] = [
                {"destination": mount["Destination"], "writable": mount["RW"]}
                for mount in inspection["Mounts"]
            ]
            result.error_type = (
                "test_timeout"
                if result.timed_out
                else "test_oom"
                if state["OOMKilled"]
                else "container_start_failed"
                if state.get("Error") or state["Status"] != "exited"
                else "tests_failed"
                if result.exit_code
                else None
            )
            result.ok = result.error_type is None
            if (
                selection is not None
                and result.exit_code == 5
                and not result.timed_out
                and ("pytest" in entry.argv[:3] or entry.argv[0].endswith("/pytest"))
            ):
                result.ok, result.error_type = False, "no_tests_collected"
            if result.exit_code == 120 and "REPOHARNESS_ENVIRONMENT_ERROR:" in result.output:
                result.ok, result.error_type = False, "runtime_environment_failed"
            if self.workspace.version() != version:
                result.ok, result.error_type = False, "stale_test_result"
            if not self.workspace.original_unchanged():
                result.ok, result.error_type = False, "source_changed"
        except KeyboardInterrupt:
            result.error_type = "test_cancelled"
            result.output = "用户取消了测试，容器清理后保留已完成的运行记录。"
            raise
        except ToolError as error:
            result.error_type, result.output = error.error_type, str(error)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            result.error_type = "execution_environment_error"
            result.output = "容器执行或状态读取失败，不能把它当作测试通过。"
        finally:
            if self._capture is not None and self._log_path is not None:
                result.output_log = (
                    str(self._log_path)
                    if self._capture.log_created and self._log_path.is_file() else None
                )
                result.output_bytes = self._capture.total
                result.output_saved_bytes = self._capture.saved
                result.output_log_truncated = (
                    self._capture.error is not None or self._capture.saved < self._capture.total
                )
            if creation_attempted:
                try:
                    removal = self.cli.run(["rm", "--force", name], check=False)
                    if removal.returncode and result.container_id is not None:
                        result.ok, result.error_type = False, "container_cleanup_failed"
                except ToolError:
                    result.ok, result.error_type = False, "container_cleanup_failed"
            # 报告是仓库代码产生的不可信数据，拒绝链接和超大文件。
            for filename in self.config.reports:
                path = artifacts / filename
                try:
                    if path.is_symlink() or not path.resolve().is_relative_to(artifacts.resolve()):
                        raise ValueError("报告路径越界")
                    if path.is_file():
                        if path.stat().st_size > 2 * 1024 * 1024:
                            raise ValueError("报告超过2 MiB上限")
                        result.reports[filename] = str(path)
                    elif result.ok:
                        result.ok, result.error_type = False, "missing_test_report"
                except (OSError, ValueError):
                    result.ok, result.error_type = False, "invalid_test_report"
            # 完成容器清理后，在原工件中补齐结果；失败和取消也保留同一份记录。
            report.write_text(result.model_dump_json(indent=2), encoding="utf-8")
        return result
