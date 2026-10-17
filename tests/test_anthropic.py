import json

import pytest

from repoharness.context.conversation import Conversation
from repoharness.contracts import Message, ToolCall, ToolDefinition, ToolResult
from repoharness.models.anthropic_message_adapter import decode_response, encode_messages
from repoharness.models.model_client import ModelClient, ModelError


def response(reason="end_turn", content=None, usage=None):
    return {
        "model": "test-claude",
        "stop_reason": reason,
        "content": content if content is not None else [{"type": "text", "text": "answer"}],
        "usage": usage or {},
    }


@pytest.mark.parametrize(
    "native, normalized",
    [
        ("end_turn", "stop"),
        ("stop_sequence", "stop"),
        ("tool_use", "tool_calls"),
        ("max_tokens", "length"),
        ("model_context_window_exceeded", "length"),
        ("pause_turn", "pause_turn"),
        ("refusal", "refusal"),
    ],
)
def test_stop_reasons_match_runtime_conditions(native, normalized):
    result = decode_response(response(native))
    assert result.finish_reason == normalized


def test_native_tool_input_becomes_internal_json_arguments():
    result = decode_response(
        response(
            "tool_use",
            [
                {"type": "text", "text": "Looking at the file."},
                {
                    "type": "tool_use",
                    "id": "toolu_1",
                    "name": "read_file",
                    "input": {"path": "你好.py"},
                },
            ],
            {"input_tokens": 12, "output_tokens": 7},
        )
    )
    assert result.content == "Looking at the file."
    assert result.tool_calls[0].id == "toolu_1"
    assert json.loads(result.tool_calls[0].arguments) == {"path": "你好.py"}
    assert result.usage.input_tokens == 12
    assert result.usage.output_tokens == 7


def test_system_is_top_level_and_parallel_tool_results_share_one_user_message():
    success = ToolResult(ok=True, output="source").model_dump_json()
    failure = ToolResult(ok=False, error_type="unknown_tool").model_dump_json()
    system, wire = encode_messages(
        [
            Message(role="system", content="system"),
            Message(role="user", content="inspect"),
            Message(
                role="assistant",
                content="Checking.",
                tool_calls=[
                    ToolCall(id="a", name="read_file", arguments='{"path":"x"}'),
                    ToolCall(id="b", name="missing"),
                ],
            ),
            Message(role="tool", tool_call_id="a", content=success),
            Message(role="tool", tool_call_id="b", content=failure),
        ]
    )
    assert system == "system"
    assert [m["role"] for m in wire] == ["user", "assistant", "user"]
    results = wire[-1]["content"]
    assert [block["tool_use_id"] for block in results] == ["a", "b"]
    assert results[0]["content"] == success
    assert results[1]["is_error"] is True
    assert wire[1]["content"][1]["input"] == {"path": "x"}


def test_signed_content_survives_response_conversation_and_next_request():
    blocks = [
        {"type": "thinking", "thinking": "internal", "signature": "opaque-signature"},
        {"type": "text", "text": "Checking."},
        {"type": "tool_use", "id": "a", "name": "read_file", "input": {"path": "x"}},
    ]
    result = decode_response(response("tool_use", blocks))
    conversation = Conversation("system", "inspect")
    conversation.append_assistant(result)
    # Stored data must not be an alias of the original decoded response.
    result.provider_metadata["anthropic"]["content"][0]["signature"] = "changed"
    _, wire = encode_messages(conversation.snapshot())
    assert wire[-1]["content"] == blocks


def test_cached_input_usage_is_included_and_missing_usage_is_unknown():
    result = decode_response(
        response(
            usage={
                "input_tokens": 3,
                "output_tokens": 4,
                "cache_read_input_tokens": 10,
                "cache_creation_input_tokens": 5,
            }
        )
    )
    assert result.usage.input_tokens == 18
    assert result.provider_metadata["anthropic"]["usage"]["input_tokens"] == 3
    assert decode_response(response()).usage.input_tokens is None


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"content": {}, "stop_reason": "end_turn"},
        {"content": [None], "stop_reason": "end_turn"},
        {
            "content": [{"type": "tool_use", "id": "a", "name": "x", "input": []}],
            "stop_reason": "tool_use",
        },
        {"content": [{"type": "text", "text": None}], "stop_reason": "end_turn"},
        {"content": [], "stop_reason": None},
    ],
)
def test_invalid_native_response_is_a_model_error(payload):
    with pytest.raises(ModelError):
        decode_response(payload)


def test_official_sdk_messages_create_receives_native_parameters(sdk_call):
    calls = sdk_call("anthropic", [response()])
    client = ModelClient(
        api_format="anthropic",
        api_key="test-only",
        model="test-claude",
        base_url="https://example.invalid/v1",
    )
    result = client.complete(
        [Message(role="system", content="system"), Message(role="user", content="hello")],
        [ToolDefinition(name="read_file", description="read", parameters={"type": "object"})],
    )
    assert result.content == "answer"
    assert calls[0]["system"] == "system"
    assert calls[0]["tools"][0]["input_schema"] == {"type": "object"}
    assert calls[0]["messages"][0]["role"] == "user"
    assert calls[0]["stream"] is False
