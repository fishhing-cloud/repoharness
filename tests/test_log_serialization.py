"""验证日志的参数对象化不会改变运行时协议，也不掩盖非法工具参数。"""

import json

import pytest

from repoharness.contracts import Message, ToolCall, ToolResult
from repoharness.models.openai_message_adapter import encode_message
from repoharness.sessions.serialization import (
    export_arguments,
    export_messages,
    export_tool_result,
)


def test_log_arguments_are_objects_while_model_protocol_and_original_text_stay_unchanged():
    """日志便于阅读，模型仍接收原始字符串；路径、引号和换行不被粗暴删除。"""
    arguments = {
        "path": "pricing/__init__.py",
        "line_numbers": True,
        "text": 'a "quoted" line\nC:\\repo\\code.py',
    }
    raw = json.dumps(arguments, ensure_ascii=False)
    message = Message(
        role="assistant", tool_calls=[ToolCall(id="one", name="read_file", arguments=raw)]
    )
    exported = export_messages([message])[0]
    wire = json.loads(json.dumps(exported, ensure_ascii=False))
    assert wire["tool_calls"][0]["arguments"] == arguments
    assert isinstance(wire["tool_calls"][0]["arguments"], dict)
    assert message.tool_calls[0].arguments == raw
    assert encode_message(message)["tool_calls"][0]["function"]["arguments"] == raw


@pytest.mark.parametrize(
    "raw, reason",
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
def test_invalid_arguments_remain_available_for_diagnosis(raw, reason):
    """无效调用保留原文和原因，不能被日志转换成成功的空参数对象。"""
    exported = export_arguments(raw)
    assert exported["arguments"] is None
    assert exported["raw_arguments"] == raw and exported["arguments_error"] == reason


def test_nested_json_strings_and_provider_metadata_are_not_normalized():
    """只解析外层参数，不修复 findings 字符串，也不修改供应商签名块或工具原文。"""
    raw = json.dumps({"findings": "[]"})
    metadata = {"anthropic": {"content": [{"type": "thinking", "signature": "opaque"}]}}
    message = Message(
        role="assistant",
        tool_calls=[ToolCall(id="one", name="submit_findings", arguments=raw)],
        provider_metadata=metadata,
    )
    tool = Message(
        role="tool",
        tool_call_id="one",
        content=ToolResult(ok=True, output='print("x")').model_dump_json(),
    )
    exported = export_messages([message, tool])
    assert exported[0]["tool_calls"][0]["arguments"]["findings"] == "[]"
    assert exported[0]["provider_metadata"] == metadata
    assert exported[1]["content"] == {"ok": True, "output": 'print("x")', "error_type": None}
    assert isinstance(tool.content, str)


def test_nested_tool_content_and_output_are_readable_in_json_file():
    """复现 content 包装 ToolResult、output 包装执行结果、内部 output 又是 JSON 的情况。"""
    summary = {"passed": 2, "failed": 0}
    execution = {"entry": "unit", "exit_code": 0, "output": json.dumps(summary)}
    result = ToolResult(ok=True, output=json.dumps(execution, ensure_ascii=False))
    original = result.model_dump_json()
    message = Message(role="tool", tool_call_id="test", content=original)
    exported = export_messages([message])[0]
    content = exported["content"]
    assert isinstance(content, dict) and content["ok"] is True
    assert content["output"]["entry"] == "unit"
    assert content["output"]["output"] == summary
    assert export_tool_result(result) == content
    saved = json.dumps(exported, ensure_ascii=False, indent=2)
    assert '\\"' not in saved  # 没有原文引号时，不再产生多层包装转义。
    assert message.content == original and result.output == json.dumps(execution, ensure_ascii=False)


@pytest.mark.parametrize("output", [
    'print("x")\nC:\\repo\\app.py', "{broken", "42", "true", "null", '"hello"',
])
def test_plain_or_invalid_output_text_is_preserved_exactly(output):
    """原始文本、路径、换行、标量和坏 JSON 都原样保留，不用删除反斜线伪造可读性。"""
    result = ToolResult(ok=False, output=output, error_type="tests_failed")
    exported = export_tool_result(result)
    assert exported == {"ok":False, "output":output, "error_type":"tests_failed"}
    assert result.output == output


def test_json_array_and_nested_wrappers_are_expanded_without_touching_text_fields():
    """数组及 output/content 可以展开，描述和源码片段等普通字符串不会被递归改写。"""
    payload = {"result": {"content": json.dumps({"output": json.dumps([{"path":"a.py"}])})},
               "snippet": '{"literal":"source text"}', "note": "[]"}
    result = export_tool_result(ToolResult(ok=True, output=json.dumps(payload)))
    assert result["output"]["result"]["content"]["output"] == [{"path":"a.py"}]
    assert result["output"]["snippet"] == payload["snippet"]
    assert result["output"]["note"] == "[]"


def test_log_conversion_preserves_both_provider_tool_messages():
    """导出日志后，OpenAI 和 Anthropic 的工具消息仍使用原始字符串，不接收日志对象。"""
    from repoharness.models.anthropic_message_adapter import encode_messages

    result = ToolResult(ok=True, output=json.dumps({"entry":"unit", "output":"text"}))
    message = Message(role="tool", tool_call_id="one", content=result.model_dump_json())
    original = message.content
    assert isinstance(export_messages([message])[0]["content"]["output"], dict)
    assert encode_message(message)["content"] == original
    _, native = encode_messages([message])
    assert native[0]["content"][0]["content"] == original
