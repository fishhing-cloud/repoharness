
import httpx2 as httpx
import openai
import pytest

from repoharness.contracts import Message, ToolCall, ToolDefinition
from repoharness.models.model_client import ModelClient, ModelError
from repoharness.models.openai_message_adapter import decode_response, encode_message


def test_wire_format_keeps_native_tool_call_ids():
    call = ToolCall(id="native-id", name="read_file", arguments='{"path":"x"}')
    wire = encode_message(Message(role="assistant", tool_calls=[call]))
    assert wire["tool_calls"][0]["function"]["arguments"] == '{"path":"x"}'
    assert wire["tool_calls"][0]["id"] == "native-id"
    observation = encode_message(
        Message(role="tool", tool_call_id="native-id", content='{"ok":true}')
    )
    assert observation == {"role": "tool", "tool_call_id": "native-id", "content": '{"ok":true}'}


def test_decode_calls_model_and_actual_usage():
    response = decode_response(
        {
            "model": "reported-model",
            "choices": [
                {
                    "finish_reason": "tool_calls",
                    "message": {
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call-id",
                                "function": {"name": "read_file", "arguments": "{bad"},
                            }
                        ],
                    },
                }
            ],
            "usage": {"prompt_tokens": 21, "completion_tokens": 8},
        }
    )
    assert response.tool_calls[0].arguments == "{bad"
    assert response.model == "reported-model"
    assert response.usage.input_tokens == 21
    assert response.usage.output_tokens == 8


def test_missing_usage_is_unknown():
    response = decode_response(
        {"choices": [{"finish_reason": "stop", "message": {"content": "answer"}}]}
    )
    assert response.usage.input_tokens is None


@pytest.mark.parametrize("payload", [{}, {"choices": []}, {"choices": [None]}])
def test_malformed_provider_payload_raises_model_error(payload):
    with pytest.raises(ModelError):
        decode_response(payload)


def new_model(**options):
    return ModelClient(
        api_format="openai",
        model="test-model",
        base_url="https://example.invalid/v1",
        **options,
    )


def test_official_sdk_create_receives_messages_and_tools(sdk_call):
    calls = sdk_call(
        "openai",
        [{"model": "test", "choices": [{"finish_reason": "stop", "message": {"content": "ok"}}]}],
    )
    result = new_model(api_key="test-only").complete(
        [Message(role="user", content="hello")],
        [ToolDefinition(name="example", description="test", parameters={"type": "object"})],
    )
    assert result.content == "ok"
    assert calls[0]["stream"] is False
    assert calls[0]["messages"] == [{"role": "user", "content": "hello"}]
    assert calls[0]["tools"][0]["function"]["name"] == "example"
    assert calls[0]["max_tokens"] == 8192


def test_sdk_status_error_does_not_expose_credentials(sdk_call):
    request = httpx.Request("POST", "https://example.invalid/v1/chat/completions")
    error = openai.AuthenticationError(
        "secret-test-key",
        response=httpx.Response(401, request=request),
        body={"error": "secret-test-key"},
    )
    sdk_call("openai", [error])
    with pytest.raises(ModelError) as raised:
        new_model(api_key="secret-test-key").complete([Message(role="user", content="hi")], [])
    assert "401" in str(raised.value)
    assert "secret-test-key" not in str(raised.value)


@pytest.mark.parametrize("error_type", [openai.APIConnectionError, openai.APITimeoutError])
def test_sdk_connection_errors_become_model_errors(sdk_call, error_type):
    error = error_type(request=httpx.Request("POST", "https://example.invalid"))
    sdk_call("openai", [error])
    with pytest.raises(ModelError, match="timed out"):
        new_model(api_key="test-only").complete([Message(role="user", content="hi")], [])


def test_empty_key_fails_before_sdk_request():
    with pytest.raises(ValueError, match="REPOHARNESS_API_KEY"):
        new_model(api_key="")


def test_usage_is_not_a_character_estimate():
    result = decode_response(
        {
            "choices": [{"finish_reason": "stop", "message": {"content": "a" * 500}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 2},
        }
    )
    assert result.usage.output_tokens == 2
