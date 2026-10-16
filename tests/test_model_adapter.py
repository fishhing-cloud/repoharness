import json
from urllib.error import HTTPError

import pytest

from repoharness.contracts import Message, ToolCall, ToolDefinition
from repoharness.models.base import ModelError
from repoharness.models.compatible import CompatibleModel, decode_response, encode_message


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


def test_actual_http_payload_uses_chat_completions_contract(monkeypatch):
    captured = {}

    class FakeHTTPResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def read(self):
            return json.dumps(
                {
                    "model": "test",
                    "choices": [{"finish_reason": "stop", "message": {"content": "ok"}}],
                }
            ).encode()

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["payload"] = json.loads(request.data)
        captured["timeout"] = timeout
        return FakeHTTPResponse()

    monkeypatch.setattr("repoharness.models.compatible.urlopen", fake_urlopen)
    model = CompatibleModel(api_key="test-only", base_url="https://example.invalid/v1")
    response = model.complete(
        [Message(role="user", content="hello")],
        [ToolDefinition(name="example", description="test", parameters={"type": "object"})],
    )
    assert response.content == "ok"
    assert captured["url"] == "https://example.invalid/v1/chat/completions"
    assert captured["payload"]["stream"] is False
    assert captured["payload"]["tools"][0]["type"] == "function"
    assert captured["payload"]["tools"][0]["function"]["name"] == "example"


def test_http_error_does_not_expose_credentials(monkeypatch):
    def fail(request, timeout):
        raise HTTPError(request.full_url, 401, "secret-test-key", None, None)

    monkeypatch.setattr("repoharness.models.compatible.urlopen", fail)
    model = CompatibleModel(api_key="secret-test-key")
    with pytest.raises(ModelError) as raised:
        model.complete([Message(role="user", content="hello")], [])
    assert "401" in str(raised.value)
    assert "secret-test-key" not in str(raised.value)


def test_empty_key_fails_before_network():
    with pytest.raises(ValueError, match="DASHSCOPE_API_KEY"):
        CompatibleModel(api_key="")


def test_usage_is_not_a_character_estimate():
    response = decode_response(
        {
            "choices": [{"finish_reason": "stop", "message": {"content": "a" * 500}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 2},
        }
    )
    assert response.usage.output_tokens == 2


def test_timeout_is_a_model_error(monkeypatch):
    def fail(request, timeout):
        raise TimeoutError

    monkeypatch.setattr("repoharness.models.compatible.urlopen", fail)
    with pytest.raises(ModelError, match="timed out"):
        CompatibleModel(api_key="test-only").complete([Message(role="user", content="hello")], [])


@pytest.mark.parametrize("body", [b"not-json", b"[]", b"\xff"])
def test_invalid_wire_body_is_a_model_error(monkeypatch, body):
    class BadResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def read(self):
            return body

    monkeypatch.setattr(
        "repoharness.models.compatible.urlopen", lambda request, timeout: BadResponse()
    )
    with pytest.raises(ModelError):
        CompatibleModel(api_key="test-only").complete([Message(role="user", content="hello")], [])
