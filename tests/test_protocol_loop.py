"""Exercise both real adapters through the same Loop and actual file tools."""

import json

import pytest
from repoharness.contracts import RuntimeConfig
from repoharness.models.model_client import ModelClient
from repoharness.runtime.loop import AgentRuntime
from repoharness.tools.read_file import ReadFileTool
from repoharness.tools.registry import ToolRegistry


def native_reply(api_format, reason, calls=False):
    if api_format == "openai":
        call_blocks = (
            [
                {
                    "id": "a",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": '{"file_path":"sample.py"}'},
                },
                {"id": "b", "type": "function", "function": {"name": "missing", "arguments": "{}"}},
            ]
            if calls
            else []
        )
        return {
            "choices": [
                {
                    "finish_reason": reason,
                    "message": {
                        "content": None if calls else "final answer",
                        "tool_calls": call_blocks,
                    },
                }
            ],
            "usage": {"prompt_tokens": 11, "completion_tokens": 5},
        }
    content = (
        [
            {
                "type": "tool_use",
                "id": "a",
                "name": "read_file",
                "input": {"file_path": "sample.py"},
            },
            {"type": "tool_use", "id": "b", "name": "missing", "input": {}},
        ]
        if calls
        else [{"type": "text", "text": "final answer"}]
    )
    return {
        "stop_reason": reason,
        "content": content,
        "usage": {"input_tokens": 11, "output_tokens": 5},
    }


@pytest.mark.parametrize("api_format", ["openai", "anthropic"])
def test_complete_tool_round_trip_using_same_runtime(tmp_path, sdk_call, api_format):
    (tmp_path / "sample.py").write_text("return 42\n", encoding="utf-8")
    call_reason = "tool_calls" if api_format == "openai" else "tool_use"
    end_reason = "stop" if api_format == "openai" else "end_turn"
    requests = sdk_call(
        api_format,
        [
            native_reply(api_format, call_reason, calls=True),
            native_reply(api_format, end_reason),
        ],
    )
    model = (
        ModelClient(
            api_format="openai",
            model="test-model",
            api_key="test-only",
            base_url="https://example.invalid/v1",
        )
        if api_format == "openai"
        else ModelClient(
            api_format="anthropic",
            api_key="test-only",
            model="test-claude",
            base_url="https://example.invalid/v1",
        )
    )
    result = AgentRuntime(
        model,
        ToolRegistry([ReadFileTool(tmp_path)]),
        system_prompt="system",
    ).run("Read the file.")
    assert result.status == "completed"
    assert result.final_text == "final answer"
    assert result.rounds == 2
    assert result.tool_counts == 2
    assert sum(usage.input_tokens for usage in result.usages) == 22
    if api_format == "openai":
        observations = requests[1]["messages"][-2:]
        assert [m["tool_call_id"] for m in observations] == ["a", "b"]
        assert "return 42" in observations[0]["content"]
        assert json.loads(observations[1]["content"])["error_type"] == "unknown_tool"
    else:
        observations = requests[1]["messages"][-1]["content"]
        assert [b["tool_use_id"] for b in observations] == ["a", "b"]
        assert "return 42" in observations[0]["content"]
        assert observations[1]["is_error"] is True


@pytest.mark.parametrize(
    "api_format, reason",
    [
        ("openai", "length"),
        ("anthropic", "max_tokens"),
    ],
)
def test_truncated_tool_calls_do_not_execute(tmp_path, sdk_call, api_format, reason):
    sdk_call(api_format, [native_reply(api_format, reason, calls=True)])
    model = (
        ModelClient(
            api_format="openai",
            model="test-model",
            api_key="test-only",
            base_url="https://example.invalid/v1",
        )
        if api_format == "openai"
        else ModelClient(
            api_format="anthropic",
            api_key="test-only",
            model="test-claude",
            base_url="https://example.invalid/v1",
        )
    )
    result = AgentRuntime(
        model,
        ToolRegistry([ReadFileTool(tmp_path)]),
        system_prompt="system",
        config=RuntimeConfig(max_rounds=1),
    ).run("Read the file.")
    assert result.status == "model_incomplete"
    assert result.tool_counts == 0
    assert not any(m.role == "tool" for m in result.messages)


@pytest.mark.parametrize(
    "api_format, base, resource, expected",
    [
        (
            "openai",
            "https://example.invalid/v1",
            "chat/completions",
            "https://example.invalid/v1/chat/completions",
        ),
        (
            "openai",
            "https://example.invalid/vendor/v1",
            "chat/completions",
            "https://example.invalid/vendor/v1/chat/completions",
        ),
        (
            "anthropic",
            "https://example.invalid",
            "v1/messages",
            "https://example.invalid/v1/messages",
        ),
        (
            "anthropic",
            "https://example.invalid/vendor",
            "v1/messages",
            "https://example.invalid/vendor/v1/messages",
        ),
    ],
)
def test_explicit_sdk_base_url_is_used_without_guessing(api_format, base, resource, expected):
    """按现有约定显式配置 SDK 基址；不再测试已移除的完整接口地址自动修正。"""
    model = ModelClient(api_format=api_format, model="test", api_key="test-only", base_url=base)
    try:
        assert str(model.client.base_url.join(resource)) == expected
    finally:
        model.client.close()


def test_unknown_format_is_configuration_error():
    """协议必须显式指定，未知格式在创建客户端时立即拒绝。"""
    with pytest.raises(ValueError, match="REPOHARNESS_API_FORMAT"):
        ModelClient(
            api_format="auto", api_key="test-only", model="test", base_url="https://example.invalid"
        )
