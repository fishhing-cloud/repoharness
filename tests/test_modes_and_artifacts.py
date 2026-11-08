"""验证模式隔离与公共工件，全部使用脚本模型，不调用模型 API 或 Docker。"""

import json
from dataclasses import replace
from pathlib import Path

import pytest
from repoharness import app
from repoharness.context.conversation import Conversation
from repoharness.contracts import ModelResponse, ToolCall, ToolResult
from repoharness.permissions.policy import PermissionPolicy
from repoharness.review.session import ReviewSession
from repoharness.settings import Settings
from repoharness.tools.base import ToolError

from tests.fakes import ScriptedModel


@pytest.fixture
def settings(tmp_path):
    """创建完整的小仓库和审查输入，运行输出保存在原目录之外。"""
    base, head = tmp_path / "base", tmp_path / "head"
    for directory, number in ((base, 1), (head, 2)):
        directory.mkdir()
        (directory / "sample.py").write_text(f"value = {number}\n", encoding="utf-8")
    review = tmp_path / "review.json"
    review.write_text(
        json.dumps({"title": "数值调整", "description": "检查变更", "base_path": str(base)}),
        encoding="utf-8",
    )
    fix_input = tmp_path / "fix-input.json"
    fix_input.write_text(
        json.dumps({"task_id": "sample-001", "title": "示例问题", "description": "核对数值行为。"}),
        encoding="utf-8",
    )
    return Settings(
        api_key="canary-api-key-must-not-be-written",
        workspace=head,
        api_format="openai",
        model="scripted-model",
        base_url="https://example.invalid",
        runs_dir=tmp_path / "runs",
        review_config_path=review,
        fix_config_path=fix_input,
        auto_environment=False,  # 离线工件测试显式关闭联网准备。
    )


def build(monkeypatch, settings, responses):
    """替换模型构造器，其他应用装配、Loop、权限和文件工具都使用真实代码。"""
    model = ScriptedModel(responses)
    monkeypatch.setattr("repoharness.tasks.runner.ModelClient", lambda **kwargs: model)
    return app.build_runtime(settings), model


def run_dir(runtime):
    """从真实任务权限取得工件目录，确保结果不落入模型可访问的代码副本。"""
    assert isinstance(runtime.tools.policy, PermissionPolicy)
    return runtime.tools.policy.workspace.run_dir


def events(directory):
    """解析每条完整 JSONL，检查运行关联和中间观察结果。"""
    return [
        json.loads(line)
        for line in (directory / "events.jsonl").read_text(encoding="utf-8").splitlines()
    ]


def test_normal_has_only_read_tools_and_never_constructs_docker(settings, monkeypatch):
    """普通查询忽略遗留配置，不装配 Docker、Review、编辑工具或业务提示词。"""

    def forbidden(*args, **kwargs):
        """任何模式误装配都会使测试直接失败。"""
        raise AssertionError("normal must not assemble execution or review")

    monkeypatch.setattr("repoharness.tasks.setup.DockerTestRunner", forbidden)
    monkeypatch.setattr("repoharness.tasks.setup.prepare_review", forbidden)
    settings = replace(settings, task_config_path=Path("missing-config.json"))
    runtime, model = build(monkeypatch, settings, [ModelResponse(content="value 是 2")])
    assert {tool.name for tool in runtime.tools.definitions()} == {
        "list_files",
        "find_files",
        "read_file",
        "search_text",
        "read_tool_result",
    }
    assert runtime.completion_validator is None
    for marker in ("get_review_diff", "submit_findings", "Docker", "edit_file", "PR review"):
        assert marker not in runtime.system_prompt
    assert runtime.run("解释 sample.py").status == "completed"
    assert len(model.requests) == 1
    assert not list(run_dir(runtime).glob("review-*"))
    assert not (run_dir(runtime) / "findings.json").exists()
    assert not (run_dir(runtime) / "report.md").exists()


@pytest.mark.parametrize("tool", ["edit_file", "run_tests", "submit_findings"])
def test_normal_policy_denies_non_read_operations_even_if_registered(settings, monkeypatch, tool):
    """不向模型展示工具之外，权限边界也必须拒绝普通模式的非只读操作。"""
    runtime, _ = build(monkeypatch, settings, [])
    with pytest.raises(ToolError, match="normal"):
        runtime.tools.policy.check_permission(tool, {})


@pytest.mark.parametrize("mode", ["review", "fix"])
def test_task_tools_follow_explicit_mode_and_configured_test_entries(
    settings, tmp_path, monkeypatch, mode
):
    """审查不注册编辑，Fix 不注册审查，只有可信入口存在才注册测试。"""
    config = tmp_path / "tests.json"
    config.write_text(
        json.dumps({"tests": {"unit": {"argv": ["python", "-m", "pytest"]}}}),
        encoding="utf-8",
    )
    runtime, _ = build(monkeypatch, replace(settings, task_mode=mode, task_config_path=config), [])
    names = {tool.name for tool in runtime.tools.definitions()}
    assert "run_tests" in names
    assert ("edit_file" in names) == (mode == "fix")
    assert ("submit_findings" in names) == (mode == "review")
    assert isinstance(runtime.completion_validator, ReviewSession) == (mode == "review")
    saved = json.loads((run_dir(runtime) / "run-config.json").read_text(encoding="utf-8"))
    assert saved["execution"]["tests"]["unit"]["argv"] == ["python", "-m", "pytest"]
    assert not (run_dir(runtime) / "task-config.json").exists()


@pytest.mark.parametrize("mode", ["normal", "fix"])
def test_common_artifacts_preserve_multiple_turns_after_context_clear(settings, monkeypatch, mode):
    """最新快照可替换，但逐轮记录和最终回答历史不能因下一轮或 clear 丢失。"""
    runtime, _ = build(
        monkeypatch,
        replace(settings, task_mode=mode, max_completion_corrections=0),
        [ModelResponse(content="第一轮回答"), ModelResponse(content="第二轮回答")],
    )
    directory = run_dir(runtime)
    # 第五天起 Fix 必须提交并重新测试；此用例只检查停止时公共工件，不伪造修复完成。
    expected = "completed" if mode == "normal" else "validation_failed"
    assert runtime.run("第一轮问题").status == expected
    fresh = Conversation(runtime.system_prompt)
    assert runtime.run("清空后的问题", conversation=fresh).status == expected
    assert (directory / "turns/0001.json").exists()
    assert (directory / "turns/0002.json").exists()
    first = json.loads((directory / "turns/0001.json").read_text(encoding="utf-8"))
    latest = json.loads((directory / "run.json").read_text(encoding="utf-8"))
    assert first["status"] == latest["status"] == expected
    if mode == "normal":
        assert first["final_text"] == "第一轮回答"
        assert latest["final_text"] == "第二轮回答"
    assert [message["role"] for message in latest["messages"]] == ["system", "user", "assistant"]
    result = (directory / "result.md").read_text(encoding="utf-8")
    if mode == "normal":
        assert "第一轮回答" in result and "第二轮回答" in result
    else:
        assert "validation_failed" in result
    assert "审查结论" not in result
    snapshot = json.loads((directory / "session.json").read_text(encoding="utf-8"))
    assert snapshot["turn"] == 2 and snapshot["status"] == expected
    assert snapshot["messages"] == latest["messages"]
    assert not (directory / "findings.json").exists()
    assert not (directory / "workspace/events.jsonl").exists()
    assert runtime.tools.policy.workspace.original_unchanged()
    assert any(
        event["event"] == "turn_finished" and event["turn"] == 2 for event in events(directory)
    )
    for path in directory.rglob("*.json"):
        assert settings.api_key not in path.read_text(encoding="utf-8")


def test_failed_tools_and_pairing_are_recorded_before_next_model_call(settings, monkeypatch):
    """失败工具是可修正观察；模型下一轮请求前已保存配对消息和完整错误事件。"""
    runtime, model = build(
        monkeypatch,
        settings,
        [
            ModelResponse(
                tool_calls=[
                    ToolCall(id="missing", name="read_file", arguments='{"file_path":"missing.py"}')
                ],
                finish_reason="tool_calls",
            ),
            ModelResponse(content="该文件不存在"),
        ],
    )
    directory = run_dir(runtime)
    complete = model.complete

    def inspect(messages, tools):
        """在真实第二次请求入口检查磁盘上的过程记录，而不只检查最终结果。"""
        if len(model.requests) == 1:
            snapshot = json.loads((directory / "session.json").read_text(encoding="utf-8"))
            assert snapshot["phase"] == "round_started" and snapshot["status"] == "running"
            assert snapshot["round"] == 2
            assert snapshot["messages"][-1]["tool_call_id"] == "missing"
        return complete(messages, tools)

    monkeypatch.setattr(model, "complete", inspect)
    assert runtime.run("读取不存在的文件").status == "completed"
    observations = [event for event in events(directory) if event["event"] == "tool_observation"]
    assert observations[0]["tool_call_id"] == "missing"
    assert not observations[0]["result"]["ok"]
    assert observations[0]["result"]["error_type"] == "file_not_found"


def test_interrupted_turn_saves_real_status(settings, monkeypatch):
    """用户中断模型调用也保存输入与停止状态，不能伪造成正常完成。"""
    runtime, model = build(monkeypatch, settings, [])

    def interrupted(*args):
        """模拟可捕获的用户中断，不强制杀死进程。"""
        raise KeyboardInterrupt

    monkeypatch.setattr(model, "complete", interrupted)
    assert runtime.run("读取 sample.py").status == "interrupted"
    directory = run_dir(runtime)
    result = json.loads((directory / "run.json").read_text(encoding="utf-8"))
    assert result["status"] == "interrupted"
    assert result["messages"][-1]["content"] == "读取 sample.py"
    assert "interrupted" in (directory / "result.md").read_text(encoding="utf-8")


def test_review_keeps_business_reports_and_also_writes_common_artifacts(settings, monkeypatch):
    """完整审查完成检查保持有效，通用结果与审查专用报告同时落盘。"""

    def call(identifier, name, **arguments):
        """构造正常原生工具参数，不引入 findings 字符串兼容处理。"""
        return ModelResponse(
            finish_reason="tool_calls",
            tool_calls=[ToolCall(id=identifier, name=name, arguments=json.dumps(arguments))],
        )

    runtime, _ = build(
        monkeypatch,
        replace(settings, task_mode="review"),
        [
            call("scope", "get_review_diff"),
            call("diff", "get_review_diff", path="sample.py"),
            call("submit", "submit_findings", summary="未发现确认问题", findings=[]),
            ModelResponse(content="已提交审查结果"),
        ],
    )
    assert runtime.run("审查变更").status == "completed"
    directory = run_dir(runtime)
    for filename in (
        "run-config.json",
        "session.json",
        "run.json",
        "result.md",
        "findings.json",
        "report.md",
        "review-input.json",
    ):
        assert (directory / filename).exists()
    assert (
        json.loads((directory / "findings.json").read_text(encoding="utf-8"))["status"]
        == "completed"
    )
    assert json.loads((directory / "run.json").read_text(encoding="utf-8"))["status"] == "completed"


def test_review_without_input_fails_before_workspace_creation(settings, monkeypatch):
    """直接构造 Settings 也不能绕过装配校验并留下无意义的任务副本。"""
    with pytest.raises(ValueError, match="REPOHARNESS_REVIEW_CONFIG"):
        build(monkeypatch, replace(settings, task_mode="review", review_config_path=None), [])
    assert not settings.runs_dir.exists()


def test_checkpoint_failure_stops_before_model_call_and_returns_artifact_error(
    settings, monkeypatch
):
    """过程目录写入失败必须停止，不能继续请求模型或回显底层敏感异常。"""
    runtime, model = build(monkeypatch, settings, [ModelResponse(content="不会执行")])
    from repoharness.sessions import recorder

    write = recorder.write_json

    def fail_snapshot(path, value):
        """仅模拟过程快照不可写，其他保存路径仍可用。"""
        if path.name == "session.json":
            raise OSError("private-host-detail")
        write(path, value)

    monkeypatch.setattr(recorder, "write_json", fail_snapshot)
    result = runtime.run("解释文件")
    assert result.status == "artifact_error" and not model.requests
    assert "private-host-detail" not in result.error
    assert (
        json.loads((run_dir(runtime) / "run.json").read_text(encoding="utf-8"))["status"]
        == "artifact_error"
    )


def test_each_tool_is_logged_before_the_next_tool_starts(settings, monkeypatch):
    """第一项观察必须在第二项工具开始前落盘，且同一工具只记录一次观察。"""
    runtime, _ = build(
        monkeypatch,
        settings,
        [
            ModelResponse(
                finish_reason="tool_calls",
                tool_calls=[
                    ToolCall(id="first", name="read_file", arguments='{"file_path":"sample.py"}'),
                    ToolCall(id="second", name="read_file", arguments='{"file_path":"sample.py"}'),
                ],
            ),
            ModelResponse(content="已读取"),
        ],
    )
    directory = run_dir(runtime)
    execute = runtime.tools.execute

    def inspect(call):
        """在第二个工具真正执行前检查磁盘，不能用结束后的事件顺序冒充即时落盘。"""
        if call.id == "second":
            observations = [
                item for item in events(directory) if item["event"] == "tool_observation"
            ]
            assert len(observations) == 1 and observations[0]["tool_call_id"] == "first"
        return execute(call)

    monkeypatch.setattr(runtime.tools, "execute", inspect)
    assert runtime.run("连续读取两次").status == "completed"
    records = events(directory)
    assert not any(item["event"] == "tool_finished" for item in records)
    observations = [item for item in records if item["event"] == "tool_observation"]
    assert [item["tool_call_id"] for item in observations] == ["first", "second"]
    assert all(item["arguments"] == {"file_path": "sample.py"} for item in observations)
    assert all(item["round"] == 1 and item["turn"] == 1 for item in observations)


def test_tool_recording_failure_stops_remaining_batch_and_preserves_results(settings, monkeypatch):
    """观察保存失败后不执行剩余工具，仍保留已完成结果及每个调用的配对反馈。"""
    runtime, model = build(
        monkeypatch,
        settings,
        [
            ModelResponse(
                finish_reason="tool_calls",
                tool_calls=[
                    ToolCall(id="first", name="read_file", arguments='{"file_path":"sample.py"}'),
                    ToolCall(id="second", name="read_file", arguments='{"file_path":"sample.py"}'),
                ],
            )
        ],
    )
    workspace = runtime.tools.policy.workspace
    original_record = type(workspace).record

    def fail_observation(self, event):
        """只模拟完整观察事件不可写，允许结束结果保存以核对真实执行状态。"""
        if event.get("event") == "tool_observation":
            raise OSError("private-host-detail")
        original_record(self, event)

    monkeypatch.setattr(type(workspace), "record", fail_observation)
    result = runtime.run("连续读取")
    assert result.status == "artifact_error" and result.tool_counts == 2
    assert result.tool_success_count == 1 and result.tool_success_rate == 0.5
    assert len(model.requests) == 1
    assert [message.tool_call_id for message in result.messages[-2:]] == ["first", "second"]
    assert result.messages[-2].content.model_dump(mode="json")["ok"]
    assert result.messages[-1].content.model_dump(mode="json")["error_type"] == "artifact_error"
    assert "private-host-detail" not in result.error


def test_rounds_follow_model_calls_and_reset_for_new_user_turn(settings, monkeypatch):
    """一次模型回复可调用多个工具；最终回答也计一轮，下个 turn 从 round 1 开始。"""
    runtime, _ = build(
        monkeypatch,
        settings,
        [
            ModelResponse(
                finish_reason="tool_calls",
                tool_calls=[
                    ToolCall(id="read", name="read_file", arguments='{"file_path":"sample.py"}')
                ],
            ),
            ModelResponse(content="第一轮回答"),
            ModelResponse(content="第二轮回答"),
        ],
    )
    conversation = Conversation(runtime.system_prompt)
    assert runtime.run("第一轮问题", conversation=conversation).rounds == 2
    assert runtime.run("第二轮问题", conversation=conversation).rounds == 1
    records = events(run_dir(runtime))
    starts = [(item["turn"], item["round"]) for item in records if item["event"] == "round_started"]
    assert starts == [(1, 1), (1, 2), (2, 1)]
    assert all(item["run_id"] == run_dir(runtime).name for item in records)
    assert all(item["task_mode"] == "normal" for item in records)
    assert all("turn" in item and "round" in item for item in records)


@pytest.mark.parametrize("mode", ["normal", "review", "fix"])
def test_result_files_include_mode_and_identity_without_trimming_history(
    settings, monkeypatch, mode
):
    """结果文件自带模式与轮次；本次不实施第 5 项，仍保存完整 Conversation 历史。"""
    runtime, _ = build(
        monkeypatch,
        replace(settings, task_mode=mode, max_completion_corrections=0),
        [ModelResponse(content="第一轮回答"), ModelResponse(content="第二轮回答")],
    )
    conversation = Conversation(runtime.system_prompt)
    runtime.run("第一轮问题", conversation=conversation)
    runtime.run("第二轮问题", conversation=conversation)
    directory = run_dir(runtime)
    for filename in ("run.json", "turns/0002.json"):
        data = json.loads((directory / filename).read_text(encoding="utf-8"))
        assert data["schema_version"] == 3
        assert data["task_mode"] == mode and data["turn"] == 2
        assert data["run_id"] == directory.name
        assert any(message["content"] == "第一轮问题" for message in data["messages"])
        assert any(message["content"] == "第二轮问题" for message in data["messages"])


def test_file_edit_keeps_only_generic_tool_observation(settings, monkeypatch):
    """编辑证据只随通用观察记录一次，不再产生独立的 file_edited 事件。"""
    runtime, _ = build(
        monkeypatch,
        replace(settings, task_mode="fix"),
        [
            ModelResponse(
                finish_reason="tool_calls",
                tool_calls=[
                    ToolCall(
                        id="edit",
                        name="edit_file",
                        arguments=json.dumps(
                            {"path": "sample.py", "old_text": "value = 2", "new_text": "value = 3"}
                        ),
                    )
                ],
            ),
            ModelResponse(content="已修改副本"),
        ],
    )
    # 编辑完成仍保留审计；缺少 submit_fix 与可见测试时，不能声称修复任务完成。
    assert runtime.run("修改数值").status == "model_error"
    records = events(run_dir(runtime))
    assert not any(item["event"] == "file_edited" for item in records)
    observations = [item for item in records if item["event"] == "tool_observation"]
    assert len(observations) == 1 and observations[0]["tool_call_id"] == "edit"
    assert observations[0]["turn"] == observations[0]["round"] == 1
    assert observations[0]["task_mode"] == "fix"
    change = observations[0]["result"]["output"]
    assert "event" not in change and change["path"] == "sample.py"
    assert change["before_sha256"] != change["after_sha256"]
    assert change["workspace_version"] == runtime.tools.policy.workspace.version()
    assert not any(item["event"] == "tool_finished" for item in records)
    assert runtime.tools.policy.workspace.original_unchanged()


def test_all_log_files_export_argument_objects_without_changing_model_messages(
    settings, monkeypatch
):
    """事件、过程快照和结果文件格式一致，传给模型的历史仍使用字符串参数。"""
    raw = '{"line_numbers":true,"file_path":"sample.py"}'
    runtime, model = build(
        monkeypatch,
        settings,
        [
            ModelResponse(
                finish_reason="tool_calls",
                tool_calls=[ToolCall(id="read", name="read_file", arguments=raw)],
            ),
            ModelResponse(content="已读取"),
        ],
    )
    result = runtime.run("读取文件")
    assert result.status == "completed"
    directory = run_dir(runtime)
    for filename in ("session.json", "run.json", "turns/0001.json"):
        data = json.loads((directory / filename).read_text(encoding="utf-8"))
        calls = [call for message in data["messages"] for call in message["tool_calls"]]
        assert calls[0]["arguments"] == {"file_path": "sample.py", "line_numbers": True}
    original_calls = [call for message in model.requests[1][0] for call in message.tool_calls]
    assert original_calls[0].arguments == raw
    assert (
        next(message for message in result.messages if message.tool_calls).tool_calls[0].arguments
        == raw
    )


def test_model_failure_has_a_round_even_without_a_response(settings, monkeypatch):
    """请求失败时也记录真实 round，不能依赖 model_response 事件递增计数。"""
    runtime, _ = build(monkeypatch, settings, [])
    assert runtime.run("解释文件").status == "model_error"
    records = events(run_dir(runtime))
    assert any(item["event"] == "round_started" and item["round"] == 1 for item in records)
    assert records[-1]["event"] == "turn_finished" and records[-1]["round"] == 1
    assert records[-1]["rounds"] == 1


@pytest.mark.parametrize(
    "name, raw, expected",
    [
        ("read_file", "{broken", "invalid_arguments"),
        ("read_file", '{"file_path":"../manifest.json"}', "permission_denied"),
        ("read_file", '{"file_path":"missing.py"}', "file_not_found"),
        ("not_a_tool", "{}", "unknown_tool"),
    ],
)
def test_every_tool_failure_has_one_complete_observation(
    settings, monkeypatch, name, raw, expected
):
    """输入、权限、执行和未知工具错误统一落盘，非法参数原文也不会丢失。"""
    runtime, _ = build(
        monkeypatch,
        settings,
        [
            ModelResponse(
                finish_reason="tool_calls",
                tool_calls=[ToolCall(id="failed", name=name, arguments=raw)],
            ),
            ModelResponse(content="工具失败已记录"),
        ],
    )
    assert runtime.run("处理失败调用").status == "completed"
    records = events(run_dir(runtime))
    observations = [item for item in records if item["event"] == "tool_observation"]
    assert len(observations) == 1
    assert observations[0]["tool_call_id"] == "failed"
    assert observations[0]["turn"] == observations[0]["round"] == 1
    assert observations[0]["result"]["error_type"] == expected
    assert not observations[0]["result"]["ok"]
    if expected == "invalid_arguments":
        assert observations[0]["raw_arguments"] == raw
        assert observations[0]["arguments_error"] == "invalid_json"
    assert not any(item["event"] == "tool_finished" for item in records)


def test_saved_and_runtime_tool_results_are_both_structured(settings, monkeypatch):
    """真实目录工具经过 Loop，内存、快照和事件都保存对象，不靠反向解析修补。"""
    runtime, model = build(
        monkeypatch,
        settings,
        [
            ModelResponse(
                finish_reason="tool_calls",
                tool_calls=[ToolCall(id="list", name="list_files", arguments="{}")],
            ),
            ModelResponse(content="已查看目录"),
        ],
    )
    result = runtime.run("查看目录")
    assert result.status == "completed"
    directory = run_dir(runtime)
    observed = next(message for message in result.messages if message.role == "tool")
    assert isinstance(observed.content, ToolResult)
    expected = observed.content.output
    assert isinstance(expected, dict)
    for filename in ("session.json", "run.json", "turns/0001.json"):
        data = json.loads((directory / filename).read_text(encoding="utf-8"))
        message = next(message for message in data["messages"] if message["role"] == "tool")
        assert isinstance(message["content"], dict)
        assert message["content"]["output"] == expected
        assert isinstance(message["content"]["output"], dict)
    observation = next(item for item in events(directory) if item["event"] == "tool_observation")
    assert observation["result"]["output"] == expected
    next_request = next(message for message in model.requests[1][0] if message.role == "tool")
    assert next_request.content == observed.content
