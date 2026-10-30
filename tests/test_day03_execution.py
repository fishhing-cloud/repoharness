"""离线验证 Docker 调用边界、结果分类和故障清理；不把模拟结果当成真实隔离验收。"""

import io
import json
import subprocess
from pathlib import Path

import pytest

from repoharness.contracts import ToolCall
from repoharness.execution.config import TaskConfig
from repoharness.execution.docker_cli import DockerCLI
from repoharness.execution.docker_runner import OUTPUT_BYTES, DockerTestRunner
from repoharness.permissions.policy import PermissionPolicy
from repoharness.tools.base import ToolError
from repoharness.tools.registry import ToolRegistry
from repoharness.tools.run_tests import RunTestsTool
from repoharness.workspaces.copy_workspace import create_workspace


class FakeCLI(DockerCLI):
    """记录 Docker 命令并返回受控元数据，不启动任何真实容器或宿主测试。"""

    def __init__(self, failure=None, exit_code=0, oom=False):
        """为当前测试配置失败阶段和模拟容器退出状态。"""
        self.prefix = ["docker"]
        self.wsl = False
        self.calls = []
        self.failure, self.exit_code, self.oom = failure, exit_code, oom

    def mount_path(self, path):
        """返回测试专用路径，避免调用 WSL。"""
        return path.as_posix()

    def run(self, arguments, *, timeout=15, check=True):
        """模拟 Docker 信息、镜像、创建、检查和移除，并保留参数供边界断言。"""
        self.calls.append(arguments)
        operation = arguments[0]
        if self.failure == operation:
            raise ToolError("docker_error", "simulated environment error")
        if operation == "image":
            output = "sha256:fixed-image\n"
        elif operation == "create":
            output = "container-id\n"
        elif operation == "inspect":
            output = json.dumps(
                [
                    {
                        "State": {
                            "ExitCode": self.exit_code,
                            "Status": "exited",
                            "OOMKilled": self.oom,
                            "Error": "",
                        },
                        "HostConfig": {
                            "NetworkMode": "none",
                            "ReadonlyRootfs": True,
                            "Privileged": False,
                        },
                        "Mounts": [{"Destination": "/input", "RW": False}],
                    }
                ]
            )
        else:
            output = "linux\n"
        return subprocess.CompletedProcess(arguments, 0, output, "")


@pytest.fixture
def task(tmp_path):
    """构造一个没有执行副作用的任务副本。"""
    source = tmp_path / "source"
    source.mkdir()
    (source / "code.py").write_text("value = 1", encoding="utf-8")
    return create_workspace(source, tmp_path / "runs")


@pytest.fixture
def config():
    """只允许一个可信入口，模型无法指定额外命令。"""
    return TaskConfig.model_validate({"tests": {"unit": {"argv": ["python", "-m", "unittest"]}}})


def make_runner(task, config, monkeypatch, cli=None, timed_out=False):
    """把测试进程输出替换为受控结果，仅验证宿主控制流。"""
    runner = DockerTestRunner(task, config, cli or FakeCLI())
    monkeypatch.setattr(runner, "_attach", lambda *args: ("unit output", False, timed_out))
    return runner


@pytest.mark.parametrize(
    "failure, expected", [("info", "docker_unavailable"), ("image", "image_unavailable")]
)
def test_environment_failure_never_falls_back_to_host(task, config, monkeypatch, failure, expected):
    """环境失败不能返回成功，也不能启动容器或宿主测试。"""
    cli = FakeCLI(failure=failure)
    runner = make_runner(task, config, monkeypatch, cli)
    result = runner.execute("unit")
    assert not result.ok and result.error_type == expected
    assert result.exit_code is None
    assert not any(call[0] == "create" for call in cli.calls)
    assert json.loads(open(result.report_path, encoding="utf-8").read())["error_type"] == expected


@pytest.mark.parametrize(
    "code, oom, timed_out, expected",
    [
        (0, False, False, None),
        (1, False, False, "tests_failed"),
        (137, True, False, "test_oom"),
        (137, False, True, "test_timeout"),
    ],
)
def test_exit_states_remain_distinct_and_containers_are_removed(
    task, config, monkeypatch, code, oom, timed_out, expected
):
    """测试断言失败、OOM 和超时不能互相冒充，所有结束路径都移除本次容器。"""
    cli = FakeCLI(exit_code=code, oom=oom)
    result = make_runner(task, config, monkeypatch, cli, timed_out).execute("unit")
    assert result.error_type == expected
    assert result.ok == (expected is None)
    assert cli.calls[-1][:2] == ["rm", "--force"]
    assert result.workspace_version == task.version()


def test_container_arguments_mount_only_read_only_task_inputs(task, config, monkeypatch):
    """参数中必须含资源/网络约束，不能挂载原仓库、Docker Socket 或传递密钥。"""
    cli = FakeCLI()
    make_runner(task, config, monkeypatch, cli).execute("unit")
    arguments = next(call for call in cli.calls if call[0] == "create")
    for flag in (
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--user=65534:65534",
        "--security-opt=no-new-privileges",
    ):
        assert flag in arguments
    joined = " ".join(arguments)
    assert str(task.source) not in joined and task.source.as_posix() not in joined
    assert "docker.sock" not in joined and "API_KEY" not in joined
    mounts = [
        arguments[index + 1] for index, argument in enumerate(arguments) if argument == "--mount"
    ]
    assert len(mounts) == 2 and all(mount.endswith(",readonly") for mount in mounts)
    assert any(argument.startswith("--memory=") for argument in arguments)
    assert any(argument.startswith("--pids-limit=") for argument in arguments)
    assert "sha256:fixed-image" in arguments


def test_single_report_supplies_command_and_receives_result_after_cleanup(
    task, config, monkeypatch
):
    """容器只读同一份命令工件；清理前不覆盖，结束后包含完整结果且不产生 spec 副本。"""
    cli = FakeCLI()
    original_run = cli.run
    report = task.run_dir / "tested-001.json"
    initial_states = []

    def inspect_report(arguments, **kwargs):
        """在创建与清理边界读取工件，确认容器执行期间的输入保持不变。"""
        if arguments[0] in {"create", "rm"}:
            state = json.loads(report.read_text(encoding="utf-8"))
            initial_states.append(state)
            assert state["argv"] == list(config.tests["unit"].argv)
            assert state["workspace_version"] == task.version()
            assert state["report_path"] == str(report)
            assert state["container_id"] is None and state["output"] == ""
        if arguments[0] == "create":
            mount = f"type=bind,source={report.as_posix()},target=/control/spec.json,readonly"
            assert mount in arguments
        return original_run(arguments, **kwargs)

    monkeypatch.setattr(cli, "run", inspect_report)
    result = make_runner(task, config, monkeypatch, cli).execute("unit")
    assert result.ok and len(initial_states) == 2
    assert initial_states[0] == initial_states[1]
    assert json.loads(report.read_text(encoding="utf-8")) == result.model_dump(mode="json")
    assert result.output == "unit output"
    assert not list(task.run_dir.glob("*-spec.json"))
    assert not list(task.run_dir.glob("repoharness-*.json"))


def test_report_numbering_continues_across_runners_and_failed_attempts(task, config, monkeypatch):
    """环境失败也占序号；重新创建 Runner 时接续编号且不覆盖已有报告。"""
    failed = make_runner(task, config, monkeypatch, FakeCLI(failure="info")).execute("unit")
    first_path = Path(failed.report_path)
    first_content = first_path.read_bytes()
    assert first_path.name == "tested-001.json" and not failed.ok
    assert json.loads(first_content)["argv"] == list(config.tests["unit"].argv)
    cli = FakeCLI()
    runner = make_runner(task, config, monkeypatch, cli)
    second = runner.execute("unit")
    third = runner.execute("unit")
    assert Path(second.report_path).name == "tested-002.json"
    assert Path(third.report_path).name == "tested-003.json"
    assert first_path.read_bytes() == first_content
    names = [call[call.index("--name") + 1] for call in cli.calls if call[0] == "create"]
    assert len(set(names)) == 2 and all(name.startswith("repoharness-") for name in names)


def test_report_numbering_uses_highest_existing_number(task, config, monkeypatch):
    """目录内编号有空缺或超过三位时仍递增，其他文件不影响编号。"""
    existing = task.run_dir / "tested-999.json"
    existing.write_text('{"previous": true}', encoding="utf-8")
    (task.run_dir / "tested-notes.json").write_text("{}", encoding="utf-8")
    result = make_runner(task, config, monkeypatch).execute("unit")
    assert Path(result.report_path).name == "tested-1000.json"
    assert existing.read_text(encoding="utf-8") == '{"previous": true}'


def test_unknown_entry_and_extra_command_parameters_are_rejected(task, config, monkeypatch):
    """模型提交 argv、环境或未声明入口时，在容器启动前得到失败反馈。"""
    cli = FakeCLI()
    rule = PermissionPolicy(task, "fix", config)
    registry = ToolRegistry(
        [RunTestsTool(task, make_runner(task, config, monkeypatch, cli))], policy=rule
    )
    for arguments, expected in [
        ({"entry": "unit", "argv": ["sh"]}, "invalid_arguments"),
        ({"entry": "unknown"}, "invalid_arguments"),
    ]:
        result = registry.execute(
            ToolCall(id="test", name="run_tests", arguments=json.dumps(arguments))
        )
        assert result.error_type == expected
    assert cli.calls == []


def test_test_failure_is_a_failed_tool_observation(task, config, monkeypatch):
    """测试退出非零时 ToolResult.ok 为 false，并保留真实退出码。"""
    rule = PermissionPolicy(task, "fix", config)
    runner = make_runner(task, config, monkeypatch, FakeCLI(exit_code=1))
    registry = ToolRegistry([RunTestsTool(task, runner)], policy=rule)
    result = registry.execute(ToolCall(id="test", name="run_tests", arguments='{"targets":[]}'))
    assert result.error_type == "tests_failed" and not result.ok
    assert result.output["exit_code"] == 1


def test_inspect_failure_still_removes_container(task, config, monkeypatch):
    """读取状态失败不能留下本次容器，也不能沿用先前的成功退出码。"""
    cli = FakeCLI(failure="inspect")
    result = make_runner(task, config, monkeypatch, cli).execute("unit")
    assert not result.ok
    assert cli.calls[-1][:2] == ["rm", "--force"]


def test_cancellation_removes_container_and_saves_cancelled_state(task, config, monkeypatch):
    """取消穿透回 Runtime，但记录和容器清理必须先完成。"""
    cli = FakeCLI()
    runner = DockerTestRunner(task, config, cli)

    def interrupt(*args):
        """模拟用户在附着容器期间取消执行。"""
        raise KeyboardInterrupt

    monkeypatch.setattr(runner, "_attach", interrupt)
    with pytest.raises(KeyboardInterrupt):
        runner.execute("unit")
    assert cli.calls[-1][:2] == ["rm", "--force"]
    reports = list(task.run_dir.glob("tested-*.json"))
    assert [path.name for path in reports] == ["tested-001.json"]
    state = json.loads(reports[0].read_text(encoding="utf-8"))
    assert state["error_type"] == "test_cancelled"
    assert state["argv"] == list(config.tests["unit"].argv)
    assert not list(task.run_dir.glob("*-spec.json"))


def test_workspace_change_during_test_invalidates_result(task, config, monkeypatch):
    """测试期间如果副本变化，退出 0 也不能给新版本声明测试通过。"""
    runner = DockerTestRunner(task, config, FakeCLI())

    def change(*args):
        """模拟外部编辑与测试并发发生。"""
        (task.path / "code.py").write_text("value = 2", encoding="utf-8")
        return "done", False, False

    monkeypatch.setattr(runner, "_attach", change)
    result = runner.execute("unit")
    assert not result.ok and result.error_type == "stale_test_result"


def test_native_backend_without_cli_fails_closed(monkeypatch):
    """找不到 Docker 时直接报告不可用，不调用任何宿主替代程序。"""
    monkeypatch.setattr("repoharness.execution.docker_cli.shutil.which", lambda name: None)
    with pytest.raises(ToolError) as failure:
        DockerCLI("native").run(["info"])
    assert failure.value.error_type == "docker_unavailable"


def test_wsl_uses_exec_and_mount_path_rejects_option_separator(tmp_path):
    """WSL 必须绕过默认 Shell，挂载路径中的逗号不能被解释成 Docker 选项。"""
    cli = DockerCLI("wsl")
    assert "--exec" in cli.prefix and "--exec" in cli.wsl_prefix
    with pytest.raises(ToolError):
        cli.mount_path(tmp_path / "a,target=other")


def test_output_capture_is_bounded_and_timeout_kills_container(task, config, monkeypatch):
    """大量输出只保留有限前缀；超时必须先向 Docker 发出 kill 再结束附着进程。"""
    cli = FakeCLI()
    runner = DockerTestRunner(task, config, cli)

    class Process:
        """模拟大量输出和等待超时，不真正执行任何命令。"""

        def __init__(self):
            """准备超限输出和等待计数。"""
            self.stdout = io.BytesIO(b"x" * (OUTPUT_BYTES + 1000))
            self.waits = 0
            self.killed = False

        def wait(self, timeout):
            """首次等待超时，终止后的第二次等待成功结束。"""
            self.waits += 1
            if self.waits == 1:
                raise subprocess.TimeoutExpired("docker", timeout)
            return -9

        def kill(self):
            """记录本地附着进程终止。"""
            self.killed = True

    process = Process()
    monkeypatch.setattr(
        "repoharness.execution.docker_runner.subprocess.Popen", lambda *args, **kwargs: process
    )
    output, truncated, timed_out = runner._attach("test-container", 1)
    assert len(output) == OUTPUT_BYTES and truncated and timed_out
    assert process.killed and ["kill", "test-container"] in cli.calls


def test_run_tests_checks_task_permission_only_once(task, config, monkeypatch):
    """测试工具只在 Registry 前置 Hook 检查权限，并从 Runner 配置暴露入口。"""
    rule = PermissionPolicy(task, "fix", config)
    original_check = PermissionPolicy.check_permission
    checks = []

    def counted_permission(self, name, arguments):
        """重复调用即报错，验证 invoke 不再引用任务权限策略。"""
        checks.append(name)
        assert len(checks) == 1
        original_check(self, name, arguments)

    monkeypatch.setattr(PermissionPolicy, "check_permission", counted_permission)
    runner = make_runner(task, config, monkeypatch)
    tool = RunTestsTool(task, runner)
    assert "targets" in tool.definition.description
    assert "unit" not in tool.definition.description
    result = ToolRegistry([tool], policy=rule).execute(
        ToolCall(id="test", name="run_tests", arguments='{"targets":[]}')
    )
    assert result.ok and checks == ["run_tests"]
    assert result.output["workspace_version"] == task.version()


def test_long_output_keeps_final_error_with_bounded_memory(task, config, monkeypatch):
    """收集数千个测试后报错时，输出摘要仍保留最后的依赖错误与退出原因。"""
    import sys

    runner = DockerTestRunner(task, config, FakeCLI())
    original_popen = subprocess.Popen
    script = "import sys; sys.stdout.write('start\\n' + 'x'*150000 + '\\nFINAL_IMPORT_ERROR\\n')"
    monkeypatch.setattr(
        "repoharness.execution.docker_runner.subprocess.Popen",
        lambda *args, **kwargs: original_popen([sys.executable, "-c", script], **kwargs),
    )
    output, truncated, timed_out = runner._attach("ignored", 10)
    assert output.splitlines()[0] == "start" and output.splitlines()[-1] == "FINAL_IMPORT_ERROR"
    assert "[middle output truncated]" in output
    assert len(output.encode()) == OUTPUT_BYTES and truncated and not timed_out


def test_run_tests_rejects_runner_from_another_workspace(task, config, monkeypatch):
    """避免传入的 workspace 与实际执行器任务不一致而运行另一个副本。"""
    runner = make_runner(task, config, monkeypatch)
    other_task = create_workspace(task.source, task.run_dir.parent)
    with pytest.raises(ValueError, match="同一个任务工作区"):
        RunTestsTool(other_task, runner)
