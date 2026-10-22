"""将运行时消息导出为可读日志，模型请求与内存中的协议保持不变。"""

import json
from collections.abc import Sequence
from typing import Any, Never

from repoharness.contracts import Message, ToolResult


def _reject_constant(value: str) -> Never:
    """拒绝 NaN/Infinity，避免把非标准 JSON 常量写进可读参数对象。"""
    raise ValueError("Non-finite JSON constant")


def export_arguments(raw: str) -> dict[str, Any]:
    """合法对象只解析一层；非法、非对象或过长参数保留原文和原因，不静默修正。"""
    if len(raw) > 64000:
        return {"arguments": None, "raw_arguments": raw, "arguments_error": "too_large"}
    try:
        value = json.loads(raw, parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        return {"arguments": None, "raw_arguments": raw, "arguments_error": "invalid_json"}
    if not isinstance(value, dict):
        return {"arguments": None, "raw_arguments": raw, "arguments_error": "expected_object"}
    return {"arguments": value}


def _readable_output(value: Any, depth: int = 0) -> Any:
    """展开 JSON 对象或数组及其 output/content 包装，保留普通文本和数字字符串。"""
    if depth >= 16:
        return value
    if isinstance(value, str):
        if not value.lstrip().startswith(("{", "[")):
            return value
        try:
            parsed = json.loads(value, parse_constant=_reject_constant)
        except (ValueError, RecursionError):
            return value
        if not isinstance(parsed, (dict, list)):
            return value
        value = parsed
    if isinstance(value, dict):
        return {
            key: _readable_output(item, depth + 1)
            if key in {"output", "content"} or isinstance(item, (dict, list))
            else item
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [
            _readable_output(item, depth + 1) if isinstance(item, (dict, list)) else item
            for item in value
        ]
    return value


def export_tool_result(result: ToolResult) -> dict[str, Any]:
    """将工具结果导出为日志对象，展开结构化 output，不修改原始 ToolResult。"""
    item = result.model_dump(mode="json")
    item["output"] = _readable_output(result.output)
    return item


def export_messages(messages: Sequence[Message]) -> list[dict[str, Any]]:
    """展开工具参数和结果，保留完整历史、普通消息文本及供应商原始元数据。"""
    exported = []
    for message in messages:
        item = message.model_dump(mode="json")
        if message.role == "tool":
            item["content"] = _readable_output(message.content)
        item["tool_calls"] = [
            {"id": call.id, "name": call.name, **export_arguments(call.arguments)}
            for call in message.tool_calls
        ]
        exported.append(item)
    return exported
