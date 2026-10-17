"""Incremental encoding must be equivalent to full encoding for both protocols."""

from copy import deepcopy
from unittest.mock import patch

import pytest

from repoharness.context.conversation import Conversation
from repoharness.contracts import Message, ModelResponse, ToolCall, ToolDefinition, ToolResult
from repoharness.models import anthropic_message_adapter, openai_message_adapter
from repoharness.models.errors import ModelError
from repoharness.models.model_client import ModelClient


@pytest.fixture
def make_client():
    clients = []

    def create(api_format):
        client = ModelClient(
            api_format=api_format, api_key="test-only", model="test",
            base_url="https://example.invalid/v1",
        )
        clients.append(client)
        return client

    yield create
    for client in clients:
        client.client.close()


def full_encode(api_format, messages):
    if api_format == "openai":
        return "", [openai_message_adapter.encode_message(message) for message in messages]
    return anthropic_message_adapter.encode_messages(messages)


def history():
    return [
        Message(role="system", content="system"),
        Message(role="user", content="inspect"),
        Message(role="user", content="extra constraint"),
        Message(
            role="assistant",
            tool_calls=[ToolCall(id="a", name="read_file"), ToolCall(id="b", name="missing")],
        ),
        Message(role="tool", tool_call_id="a", content='{"ok":true,"output":"source"}'),
        Message(role="system", content="additional system instruction"),
        Message(role="tool", tool_call_id="b", content='{"ok":false,"error_type":"missing"}'),
        Message(role="user", content="continue"),
        Message(
            role="assistant",
            content="answer",
            provider_metadata={"anthropic": {"content": [
                {"type": "thinking", "thinking": "internal", "signature": "signed"},
                {"type": "text", "text": "answer"},
            ]}},
        ),
    ]


@pytest.mark.parametrize("api_format", ["openai", "anthropic"])
def test_every_append_boundary_matches_full_encoding(api_format, make_client):
    messages = history()
    # Include boundaries inside parallel results, repeated roles and system blocks.
    for boundary in range(len(messages) + 1):
        cache = make_client(api_format)
        first = cache._encode_new_messages(messages[:boundary])
        saved = deepcopy(first)
        assert first == full_encode(api_format, messages[:boundary])
        assert cache._encode_new_messages(messages) == full_encode(api_format, messages)
        assert first == saved  # Later merges must not rewrite an earlier request.


@pytest.mark.parametrize("api_format", ["openai", "anthropic"])
def test_repeated_snapshots_encode_only_new_messages(api_format, make_client):
    cache = make_client(api_format)
    conversation = Conversation("system", "hello")
    adapter = openai_message_adapter if api_format == "openai" else anthropic_message_adapter
    function = "encode_message" if api_format == "openai" else "encode_messages"
    with patch.object(adapter, function, wraps=getattr(adapter, function)) as encode:
        cache._encode_new_messages(conversation.snapshot())
        initial_calls = encode.call_count
        cache._encode_new_messages(conversation.snapshot())
        assert encode.call_count == initial_calls
        conversation.append_assistant(ModelResponse(content="answer"))
        cache._encode_new_messages(conversation.snapshot())
        assert encode.call_count == initial_calls + 1
        added = encode.call_args.args[0]
        if api_format == "anthropic":
            assert len(added) == 1
            added = added[0]
        assert added.role == "assistant" and added.content == "answer"


@pytest.mark.parametrize("api_format", ["openai", "anthropic"])
@pytest.mark.parametrize("change", ["edit", "truncate", "new_session", "clear", "nested_edit"])
def test_changed_history_rebuilds_without_stale_data(api_format, change, make_client):
    cache = make_client(api_format)
    messages = history()
    cache._encode_new_messages(messages)
    if change == "edit":
        messages[0].content = "new system"
    elif change == "truncate":
        messages = messages[:2]
    elif change == "new_session":
        messages = [Message(role="system", content="other"), Message(role="user", content="new")]
    elif change == "clear":
        messages = []
    else:
        messages[3].tool_calls[0].arguments = '{"path":"changed.py"}'
        messages[-1].provider_metadata["anthropic"]["content"][0]["signature"] = "new signature"
    assert cache._encode_new_messages(messages) == full_encode(api_format, messages)
    messages.append(Message(role="user", content="next"))
    assert cache._encode_new_messages(messages) == full_encode(api_format, messages)


def test_invalid_suffix_does_not_poison_anthropic_cache(make_client):
    cache = make_client("anthropic")
    messages = [Message(role="user", content="hello")]
    first = deepcopy(cache._encode_new_messages(messages))
    invalid = Message(role="assistant", tool_calls=[ToolCall(id="a", name="read", arguments="{")])
    with pytest.raises(ModelError):
        cache._encode_new_messages([*messages, invalid])
    assert cache._encode_new_messages(messages) == first
    invalid.tool_calls[0].arguments = "{}"
    expected = full_encode("anthropic", [*messages, invalid])
    assert cache._encode_new_messages([*messages, invalid]) == expected


@pytest.mark.parametrize("api_format", ["openai", "anthropic"])
def test_cache_is_per_client_not_global(api_format, make_client):
    first, second = make_client(api_format), make_client(api_format)
    first._encode_new_messages([Message(role="user", content="private to first")])
    assert second._encode_new_messages([Message(role="user", content="second")]) == full_encode(
        api_format, [Message(role="user", content="second")]
    )


@pytest.mark.parametrize("api_format", ["openai", "anthropic"])
def test_complete_reuses_encoding_but_decodes_each_new_reply(api_format, sdk_call):
    reply = (
        {"choices": [{"finish_reason": "stop", "message": {"content": "ok"}}]}
        if api_format == "openai"
        else {"stop_reason": "end_turn", "content": [{"type": "text", "text": "ok"}]}
    )
    calls = sdk_call(api_format, [deepcopy(reply) for _ in range(3)])
    client = ModelClient(
        api_format=api_format, api_key="test-only", model="test",
        base_url="https://example.invalid/v1",
    )
    adapter = openai_message_adapter if api_format == "openai" else anthropic_message_adapter
    name = "encode_message" if api_format == "openai" else "encode_messages"
    conversation = Conversation("system", "question")
    with (
        patch.object(adapter, name, wraps=getattr(adapter, name)) as encode,
        patch.object(adapter, "decode_response", wraps=adapter.decode_response) as decode,
    ):
        response = client.complete(conversation.snapshot(), [])
        encoded_count = encode.call_count
        assert client.complete(conversation.snapshot(), []).content == "ok"
        assert encode.call_count == encoded_count
        assert response.content == "ok"
        conversation.append_assistant(ModelResponse(
            tool_calls=[ToolCall(id="a", name="read_file", arguments="{}")],
        ))
        conversation.append_results([("a", ToolResult(ok=True, output="source"))])
        assert client.complete(conversation.snapshot(), []).content == "ok"
        added = encode.call_args.args[0]
        if api_format == "anthropic":
            assert len(added) == 2
        else:
            assert encode.call_count == encoded_count + 2
        assert decode.call_count == 3
    system, expected = full_encode(api_format, conversation.snapshot())
    assert calls[-1]["messages"] == expected
    if system:
        assert calls[-1]["system"] == system
    assert calls[0]["messages"] == calls[1]["messages"]
    client.client.close()


@pytest.mark.parametrize("api_format", ["openai", "anthropic"])
def test_tool_definitions_encode_only_added_or_changed_tools(api_format, sdk_call, make_client):
    reply = (
        {"choices": [{"finish_reason": "stop", "message": {"content": "ok"}}]}
        if api_format == "openai"
        else {"stop_reason": "end_turn", "content": [{"type": "text", "text": "ok"}]}
    )
    requests = sdk_call(api_format, [deepcopy(reply) for _ in range(9)])
    client = make_client(api_format)
    adapter = openai_message_adapter if api_format == "openai" else anthropic_message_adapter
    first = ToolDefinition(name="read", description="read", parameters={"type": "object"})
    second = ToolDefinition(name="search", description="search", parameters={"type": "object"})
    messages = [Message(role="user", content="inspect")]
    with patch.object(adapter, "encode_tool", wraps=adapter.encode_tool) as encode:
        client.complete(messages, [first])
        assert encode.call_count == 1
        saved = deepcopy(requests[0]["tools"])
        client.complete(messages, [first.model_copy(deep=True)])
        assert encode.call_count == 1
        client.complete(messages, [first, second])
        assert encode.call_count == 2
        client.complete(messages, [second, first])
        assert encode.call_count == 2
        expected = [adapter.encode_tool(second), adapter.encode_tool(first)]
        assert requests[-1]["tools"] == expected
        # Count only encodings performed by complete(), not the expectation above.
        encode.reset_mock()
        first.parameters["required"] = ["path"]
        client.complete(messages, [second, first])
        assert encode.call_count == 1
        assert requests[0]["tools"] == saved
        first.description = "changed description"
        client.complete(messages, [second, first])
        assert encode.call_count == 2
        client.complete(messages, [first])
        assert encode.call_count == 2
        assert list(client._tool_cache) == ["read"]
        client.complete(messages, [])
        assert "tools" not in requests[-1]
        assert client._tool_cache == {}
        client.complete(messages, [first])
        assert encode.call_count == 3

