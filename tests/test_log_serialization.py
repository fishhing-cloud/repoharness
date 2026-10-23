"""验证对象保留到协议/落盘边界，不递归解析工具返回的文本。"""

import json

import pytest
from pydantic import ValidationError

from repoharness.context.conversation import Conversation
from repoharness.contracts import Message, ToolCall, ToolResult
from repoharness.models.anthropic_message_adapter import encode_messages
from repoharness.models.openai_message_adapter import encode_message
from repoharness.sessions.recorder import export_arguments, export_messages


def test_log_arguments_are_objects_while_model_protocol_keeps_raw_text():
    """参数日志只解析外层，不修改模型参数、源码字符串或 Windows 路径。"""
    arguments = {"path": "pricing/__init__.py", "text": 'a "quoted" line\nC:\\repo\\a.py'}
    raw = json.dumps(arguments, ensure_ascii=False)
    message = Message(
        role="assistant", tool_calls=[ToolCall(id="one", name="read_file", arguments=raw)]
    )
    exported = export_messages([message])[0]
    assert exported["tool_calls"][0]["arguments"] == arguments
    assert message.tool_calls[0].arguments == raw
    assert encode_message(message)["tool_calls"][0]["function"]["arguments"] == raw


@pytest.mark.parametrize(
    "raw,reason",
    [
        ("{broken", "invalid_json"),
        ("[]", "expected_object"),
        ("null", "expected_object"),
        ('"string"', "expected_object"),
        ('{"x": NaN}', "invalid_json"),
        ("x" * 64001, "too_large"),
    ],
    ids=["broken", "array", "null", "string", "non-finite", "oversized"],
)
def test_invalid_arguments_keep_original_text(raw, reason):
    """失败参数保留原文，不为了日志可读性把调用偷偷修复成空对象。"""
    exported = export_arguments(raw)
    assert exported == {"arguments": None, "raw_arguments": raw, "arguments_error": reason}


def test_nested_argument_strings_and_provider_metadata_are_unchanged():
    """findings 字符串和供应商签名块保持原样，日志不会递归猜测文本含义。"""
    metadata = {"anthropic": {"content": [{"type": "thinking", "signature": "opaque"}]}}
    message = Message(
        role="assistant",
        provider_metadata=metadata,
        tool_calls=[
            ToolCall(id="one", name="submit_findings", arguments=json.dumps({"findings": "[]"}))
        ],
    )
    exported = export_messages([message])[0]
    assert exported["tool_calls"][0]["arguments"]["findings"] == "[]"
    assert exported["provider_metadata"] == metadata


def test_conversation_keeps_result_object_without_early_json_encoding(monkeypatch):
    """禁止调用 model_dump_json，仍能保存、复制和导出结构化工具消息。"""
    result = ToolResult(ok=True, output={"entries": [{"path": "a.py"}]})

    def forbidden(*args, **kwargs):
        """提前编码会立即使测试失败，避免只在落盘阶段反向修补字符串。"""
        raise AssertionError("Conversation must not serialize a tool result")

    monkeypatch.setattr(ToolResult, "model_dump_json", forbidden)
    conversation = Conversation("system")
    conversation.append_results([("one", result)])
    result.output["entries"][0]["path"] = "changed.py"
    stored = conversation.snapshot()[-1]
    assert isinstance(stored.content, ToolResult)
    assert stored.content.output == {"entries": [{"path": "a.py"}]}
    exported = export_messages([stored])[0]
    assert isinstance(exported["content"], dict)
    assert isinstance(exported["content"]["output"], dict)
    assert '\\"' not in json.dumps(exported, ensure_ascii=False)


@pytest.mark.parametrize(
    "output",
    [
        'print("x")\nC:\\repo\\a.py',
        '{"literal":"source text"}',
        "[1, 2]",
        "{broken",
        "42",
        "true",
        "null",
        '"hello"',
    ],
)
def test_text_output_is_preserved_even_when_it_looks_like_json(output):
    """读取的文件原文和容器 stdout 是文本，不能被日志当作额外结果对象展开。"""
    result = ToolResult(ok=True, output=output)
    message = Message(role="tool", tool_call_id="one", content=result)
    exported = export_messages([message])[0]
    assert exported["content"]["output"] == output
    assert message.content.output == output


@pytest.mark.parametrize(
    "output",
    [
        {"result": {"content": {"output": [{"path": "a.py"}]}}},
        [{"path": "a.py"}],
        {"entry": "unit", "output": '{"passed":2}'},
    ],
)
def test_structured_output_is_naturally_serialized_once(output):
    """字典和列表自然成为 JSON 对象；内部文本字段仍保留原文。"""
    message = Message(role="tool", tool_call_id="one", content=ToolResult(ok=True, output=output))
    exported = message.model_dump(mode="json")
    assert json.loads(json.dumps(exported))["content"]["output"] == output
    restored = Message.model_validate_json(message.model_dump_json())
    assert isinstance(restored.content, ToolResult)
    assert restored.content.output == output


@pytest.mark.parametrize("ok", [True, False])
def test_both_adapters_encode_only_at_sdk_boundary(ok):
    """内存和日志保持对象，两个协议的文本字段才生成 JSON 字符串，错误标记一致。"""
    result = ToolResult(
        ok=ok, output={"entry": "unit", "output": "text"}, error_type=None if ok else "tests_failed"
    )
    message = Message(role="tool", tool_call_id="one", content=result)
    before = message.model_copy(deep=True)
    openai = encode_message(message)
    _, native = encode_messages([message])
    block = native[0]["content"][0]
    assert isinstance(openai["content"], str)
    assert json.loads(openai["content"]) == result.model_dump(mode="json")
    assert block["content"] == openai["content"]
    assert block.get("is_error", False) is (not ok)
    assert message == before and isinstance(message.content, ToolResult)


def test_tool_result_is_not_valid_as_assistant_text():
    """普通消息保持文本约束，不让结构化工具对象污染模型的自然语言回复。"""
    with pytest.raises(ValidationError):
        Message(role="assistant", content=ToolResult(ok=True, output={}))
