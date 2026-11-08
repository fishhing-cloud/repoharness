"""注入 SDK 故障与截断验证 R1；不访问网络、不消耗模型 API。"""

import json
from copy import deepcopy

import anthropic
import httpx2 as httpx
import openai
import pytest

from repoharness.contracts import ModelResponse, ReliabilityConfig, RunResult, RuntimeConfig
from repoharness.evaluation.benchmark import load_artifact, usage
from repoharness.evaluation.reporting import save_summary
from repoharness.execution.config import TaskConfig
from repoharness.models.errors import ModelError
from repoharness.models.model_client import ModelClient, retry_after_seconds
from repoharness.runtime.loop import AgentRuntime
from repoharness.sessions.recorder import SessionRecorder
from repoharness.tools.registry import ToolRegistry
from repoharness.workspaces.copy_workspace import create_workspace
from tests.test_metrics import row
from tests.test_protocol_loop import native_reply
from tests.test_runtime import EchoTool, echo_call, tool_response


class FaultModel:
    """按次序返回响应或抛出异常，保存每次输入以核对历史及副作用不被重放。"""

    def __init__(self, replies):
        self.replies = iter(replies)
        self.requests = []

    def complete(self, messages, tools):
        self.requests.append(deepcopy(messages))
        result = next(self.replies)
        if isinstance(result, BaseException):
            raise result
        return result


def runtime(model, tools=(), **options):
    """构造真实 Loop；延迟设为零以离线检查恢复，不改变轮数和工具执行逻辑。"""
    return AgentRuntime(
        model,
        ToolRegistry(tools),
        system_prompt="system",
        config=RuntimeConfig(reliability=ReliabilityConfig(retry_delay_seconds=0, **options)),
    )


@pytest.mark.parametrize("api_format", ["openai", "anthropic"])
@pytest.mark.parametrize("kind", ["connection", "timeout", "rate_limit", "server"])
def test_both_sdk_formats_retry_transient_errors(api_format, kind, sdk_call):
    """两种真实 SDK 异常进入统一分类并有限恢复，每次失败用量保持未知。"""
    sdk = openai if api_format == "openai" else anthropic
    request = httpx.Request("POST", "https://example.invalid")
    if kind == "connection":
        error = sdk.APIConnectionError(request=request)
    elif kind == "timeout":
        error = sdk.APITimeoutError(request=request)
    else:
        error = sdk.APIStatusError(
            "secret-must-not-leak",
            response=httpx.Response(429 if kind == "rate_limit" else 503, request=request),
            body={"secret": "hidden"},
        )
    end = "stop" if api_format == "openai" else "end_turn"
    requests = sdk_call(api_format, [error, native_reply(api_format, end)])
    client = ModelClient(
        api_format=api_format, api_key="fake", model="test", base_url="https://example.invalid"
    )
    result = runtime(client).run("hello")
    assert result.status == "completed" and len(requests) == result.rounds == 2
    assert result.reliability_metrics()["model_retries"] == 1
    assert result.model_attempts[0].error_type == ("http_error" if kind == "server" else kind)
    assert result.model_attempts[0].usage is None
    assert result.usages[0].input_tokens is None
    assert "secret-must-not-leak" not in result.model_dump_json()


@pytest.mark.parametrize("api_format", ["openai", "anthropic"])
@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
def test_permanent_http_errors_are_not_retried(api_format, status, sdk_call):
    """认证和参数错误立即返回，不能靠重试耗费预算或泄露服务端错误正文。"""
    sdk = openai if api_format == "openai" else anthropic
    error = sdk.APIStatusError(
        "private body",
        response=httpx.Response(status, request=httpx.Request("POST", "https://example.invalid")),
        body={"key": "secret"},
    )
    requests = sdk_call(api_format, [error])
    result = runtime(
        ModelClient(
            api_format=api_format, api_key="fake", model="test", base_url="https://example.invalid"
        )
    ).run("hello")
    assert result.status == "model_error" and len(requests) == 1
    assert result.model_attempts[0].status_code == status
    assert result.reliability_metrics()["model_retries"] == 0
    assert "private body" not in result.error


def test_retry_keeps_successful_tools_and_does_not_repeat_effects():
    """一次工具操作后的连接失败只重试 complete，不重复工具或追加重复历史。"""
    tool = EchoTool()
    model = FaultModel(
        [
            tool_response(echo_call()),
            ModelError("temporary", error_type="connection", retryable=True),
            ModelResponse(content="done"),
        ]
    )
    result = runtime(model, [tool]).run("one action")
    assert result.status == "completed" and tool.values == ["hello"]
    assert result.tool_counts == 1 and result.rounds == 3
    assert model.requests[1] == model.requests[2]
    assert len([m for m in result.messages if m.role == "tool"]) == 1


def test_retry_exhaustion_is_bounded_and_every_attempt_counted():
    """连续临时故障最多三次真实请求，且不因失败没有 usage 就忽略这些尝试。"""
    model = FaultModel([ModelError("temporary", retryable=True) for _ in range(3)])
    result = runtime(model).run("hello")
    assert result.status == "model_error" and len(model.requests) == result.rounds == 3
    assert result.reliability_metrics() == {
        "api_attempts": 3,
        "model_retries": 2,
        "incomplete_responses": 0,
        "incomplete_recoveries": 0,
        "unknown_usage_attempts": 3,
    }


def test_retries_cannot_exceed_round_budget():
    """即使允许重试更多次，也不能突破原有模型轮数总上限。"""
    model = FaultModel([ModelError("temporary", retryable=True) for _ in range(2)])
    agent = runtime(model)
    agent.config.max_rounds = 2
    result = agent.run("hello")
    assert len(model.requests) == result.rounds == 2


def test_retry_after_backoff_and_excessive_server_wait(monkeypatch):
    """尊重 Retry-After；超过允许等待时直接停，不能提前重试违背服务端限流。"""
    waits = []
    monkeypatch.setattr("repoharness.runtime.loop.time.sleep", waits.append)
    model = FaultModel(
        [ModelError("rate", retryable=True, retry_after=7), ModelResponse(content="done")]
    )
    assert runtime(model).run("hello").status == "completed"
    assert waits == [7]
    model = FaultModel([ModelError("rate", retryable=True, retry_after=300)])
    assert runtime(model).run("hello").status == "model_error"
    assert len(model.requests) == 1 and waits == [7]


@pytest.mark.parametrize(
    "value, expected",
    [("2.5", 2.5), ("-3", 0), ("nan", None), ("inf", None), ("invalid", None), (None, None)],
)
def test_retry_after_is_validated(value, expected):
    """服务端头部只能产生有限等待值，不作为任意异常正文或命令记录。"""
    assert retry_after_seconds(value) == expected


@pytest.mark.parametrize("api_format", ["openai", "anthropic"])
def test_truncation_recovery_discards_partial_calls_and_uses_clean_history(api_format, sdk_call):
    """截断响应里即使有工具调用也全部丢弃；恢复输入没有未配对工具或残缺 JSON。"""
    truncated = "length" if api_format == "openai" else "max_tokens"
    end = "stop" if api_format == "openai" else "end_turn"
    requests = sdk_call(
        api_format, [native_reply(api_format, truncated, calls=True), native_reply(api_format, end)]
    )
    result = runtime(
        ModelClient(
            api_format=api_format, api_key="fake", model="test", base_url="https://example.invalid"
        )
    ).run("hello")
    assert result.status == "completed" and result.tool_counts == 0 and len(requests) == 2
    assert len(result.incomplete_responses) == 1
    assert not any(m.tool_calls or m.role == "tool" for m in result.messages)
    assert not any(m["role"] == "assistant" for m in requests[1]["messages"])
    assert result.reliability_metrics()["incomplete_recoveries"] == 1
    assert sum(x.output_tokens for x in result.usages) == 10


def test_second_truncation_stops_and_preserves_both_partial_responses():
    """恢复次数耗尽后保留两次响应，不能无限追加“继续”消息。"""
    model = FaultModel([ModelResponse(content="partial", finish_reason="length") for _ in range(2)])
    result = runtime(model).run("hello")
    assert result.status == "model_incomplete" and len(model.requests) == 2
    assert len(result.incomplete_responses) == 2


@pytest.mark.parametrize("api_format", ["openai", "anthropic"])
def test_sdk_truncated_arguments_need_not_form_a_valid_tool(api_format, sdk_call):
    """截断到工具名称、ID或参数中途时，也应保留 usage 并恢复，不能提前当协议错误终止。"""
    if api_format == "openai":
        partial = {
            "choices": [
                {
                    "finish_reason": "length",
                    "message": {
                        "content": None,
                        "tool_calls": [{"function": {"arguments": '{"path":'}}],
                    },
                }
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
        }
    else:
        partial = {
            "stop_reason": "max_tokens",
            "content": [{"type": "tool_use", "input": '{"path":'}],
            "usage": {"input_tokens": 10, "output_tokens": 5},
        }
    end = "stop" if api_format == "openai" else "end_turn"
    requests = sdk_call(api_format, [partial, native_reply(api_format, end)])
    result = runtime(
        ModelClient(
            api_format=api_format, api_key="fake", model="test", base_url="https://example.invalid"
        )
    ).run("hello")
    assert result.status == "completed" and len(requests) == 2 and result.tool_counts == 0
    assert result.usages[0].input_tokens == 10
    assert result.incomplete_responses[0].provider_metadata


@pytest.mark.parametrize("reason", ["refusal", "content_filter", "context_window_exceeded"])
def test_refusal_and_context_overflow_are_not_output_recovery(reason):
    """拒绝与上下文窗口超限不能误当作输出截断，重复请求同一上下文无法解决这些情况。"""
    model = FaultModel([ModelResponse(finish_reason=reason)])
    result = runtime(model).run("hello")
    assert result.status == "model_incomplete" and len(model.requests) == 1
    assert result.reliability_metrics()["incomplete_recoveries"] == 0


def test_time_budget_blocks_retry_without_sleeping(monkeypatch):
    """剩余时限不足一次退避时立刻保存并停止，不再启动新请求。"""
    waits = []
    monkeypatch.setattr("repoharness.runtime.loop.time.sleep", waits.append)
    model = FaultModel([ModelError("temporary", retryable=True, retry_after=2)])
    result = runtime(model, max_elapsed_seconds=1).run("hello")
    assert result.status == "time_limit" and waits == [] and len(model.requests) == 1


def test_cancel_during_backoff_preserves_attempt_and_history(monkeypatch):
    """等待期间取消不会再调用模型，也不会丢掉之前的合法消息和失败记录。"""

    def cancel(delay):
        raise KeyboardInterrupt

    monkeypatch.setattr("repoharness.runtime.loop.time.sleep", cancel)
    model = FaultModel([ModelError("temporary", retryable=True)])
    result = runtime(model).run("hello")
    assert result.status == "interrupted" and len(model.requests) == 1
    assert result.model_attempts[0].status == "error"


def test_request_audit_failure_stops_before_model_call():
    """请求开始的审计写入失败时，不执行未记录的 API 或工具。"""
    model = FaultModel([])
    agent = runtime(model)

    def fail(event, details):
        raise OSError("disk full")

    agent.on_model_event = fail
    assert agent.run("hello").status == "artifact_error"
    assert model.requests == []


def test_checkpoint_cancel_stops_before_model_and_saves_interruption():
    """检查点期间的用户取消也通过结束回调，不越过取消去执行下一次请求。"""
    model = FaultModel([])
    agent = runtime(model)
    stopped = []

    def cancel(*args):
        raise KeyboardInterrupt

    agent.on_checkpoint = cancel
    agent.on_run_finished = stopped.append
    assert agent.run("hello").status == "interrupted"
    assert stopped[0].status == "interrupted" and model.requests == []


def test_response_without_usage_is_counted_as_unknown():
    """收到响应但提供方未报 Token 时，同样属于用量未知，不只统计连接失败。"""
    result = runtime(FaultModel([ModelResponse(content="done")])).run("hello")
    assert result.reliability_metrics()["unknown_usage_attempts"] == 1


def test_work_env_controls_reliability_without_changing_model_credentials(tmp_path, monkeypatch):
    """工作入口能覆盖恢复参数，0时限被解析为关闭；示例测试只使用假凭据。"""
    from repoharness.settings import load_settings

    for name in (
        "REPOHARNESS_MAX_MODEL_RETRIES",
        "REPOHARNESS_MODEL_TIMEOUT_SECONDS",
        "REPOHARNESS_MAX_INCOMPLETE_RECOVERIES",
        "REPOHARNESS_MAX_ELAPSED_SECONDS",
    ):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / ".env").write_text(
        "REPOHARNESS_API_FORMAT=openai\nREPOHARNESS_API_KEY=fake\n"
        "REPOHARNESS_MODEL=offline\nREPOHARNESS_BASE_URL=https://example.invalid\n"
        "REPOHARNESS_WORKSPACE=.\nREPOHARNESS_MAX_MODEL_RETRIES=1\n"
        "REPOHARNESS_MODEL_TIMEOUT_SECONDS=30\nREPOHARNESS_MAX_INCOMPLETE_RECOVERIES=0\n"
        "REPOHARNESS_MAX_ELAPSED_SECONDS=0\n",
        encoding="utf-8",
    )
    settings = load_settings(tmp_path)
    assert settings.reliability.max_model_retries == 1
    assert settings.reliability.model_timeout_seconds == 30
    assert settings.reliability.max_incomplete_recoveries == 0
    assert settings.reliability.max_elapsed_seconds is None


def test_unknown_failed_usage_keeps_known_subtotal_in_summary(tmp_path):
    """重试成功后展示已知用量，并保留失败调用的缺失标记。"""
    from repoharness.contracts import TokenUsage

    model = FaultModel(
        [
            ModelError("temporary", retryable=True),
            ModelResponse(content="done", usage=TokenUsage(input_tokens=11, output_tokens=5)),
        ]
    )
    result = runtime(model).run("hello")
    counted = usage(result)
    assert counted["input_tokens"] == counted["known_input_tokens"] == 11
    assert counted["missing_input_tokens"] == 1
    summary = save_summary(
        tmp_path,
        "run",
        [row(usage=counted, reliability=result.reliability_metrics(), model_rounds=result.rounds)],
        1,
    )
    assert summary["usage"]["input_tokens"]["known_total"] == 11
    assert summary["reliability"]["api_attempts"] == 2
    assert summary["usage"]["input_tokens"]["partial_runs"] == 1
    assert summary["usage"]["input_tokens"]["unknown_runs"] == 0
    assert "11（已知部分；1 次调用用量缺失）" in (tmp_path / "summary.md").read_text(
        encoding="utf-8"
    )


def test_partial_response_artifacts_and_load_old_metric_compatibility(tmp_path):
    """截断原文独立落盘且不进入会话；score 能读取恢复统计，旧结果缺失项保持未知。"""
    source = tmp_path / "repo"
    source.mkdir()
    (source / "a.py").write_text("x=1\n")
    workspace = create_workspace(source, tmp_path / "runs")
    recorder = SessionRecorder(
        workspace, "normal", {"execution": TaskConfig().model_dump(mode="json")}
    )
    model = FaultModel(
        [
            ModelResponse(tool_calls=[echo_call()], finish_reason="length"),
            ModelResponse(content="done"),
        ]
    )
    agent = runtime(model)
    agent.on_checkpoint = recorder.checkpoint
    agent.on_model_event = recorder.observe_model
    agent.on_run_finished = recorder.finish
    result = agent.run("hello")
    assert result.status == "completed"
    files = list((workspace.run_dir / "incomplete-responses").glob("*.json"))
    assert len(files) == 1
    partial = json.loads(files[0].read_text(encoding="utf-8"))
    assert isinstance(partial["tool_calls"][0]["arguments"], dict)
    saved = json.loads((workspace.run_dir / "run.json").read_text(encoding="utf-8"))
    assert saved["reliability"]["api_attempts"] == 2
    assert (
        load_artifact(workspace.run_dir).result.reliability_metrics()["incomplete_responses"] == 1
    )
    assert RunResult(status="completed", rounds=2).reliability_metrics()["model_retries"] is None
