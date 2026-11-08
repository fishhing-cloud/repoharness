"""按工具语义生成有界预览，原始结果与完成验证使用的数据保持不变。"""

import json
import re
from typing import Any

from repoharness.context.results import json_text
from repoharness.contracts import ToolCall, ToolResult


def line_prefix(text: str, budget: int) -> tuple[str, bool]:
    """尽量在完整行末尾截取；超长单行只能截取字符并明确标为不完整。"""
    if len(text) <= budget:
        return text, True
    end = text.rfind("\n", 0, budget)
    return (text[: end + 1], True) if end >= 0 else (text[:budget], False)


def test_excerpt(text: str, budget: int) -> list[dict[str, Any]]:
    """优先展示首个失败区域与末尾汇总，片段都携带原文字符位置。"""
    if len(text) <= budget:
        return [{"start_char": 0, "end_char": len(text), "text": text}]
    match = re.search(r"(?m)^_{3,}.*|^=+ (?:FAILURES|ERRORS)|^Traceback", text)
    tail_size = budget // 3 if match else budget * 2 // 3
    start = max(0, match.start() - 100) if match else 0
    end = min(len(text), start + budget - tail_size)
    tail_start = max(end, len(text) - tail_size)
    return [
        {"start_char": start, "end_char": end, "text": text[start:end]},
        {"start_char": tail_start, "end_char": len(text), "text": text[tail_start:]},
    ]


def bounded_metadata(values: dict[str, Any], limit: int = 1000) -> dict[str, Any]:
    """小型元数据保持结构；过长字段显式引用原文，避免它挤掉整个预览。"""
    return {
        key: value if len(json_text(value)) <= limit else {"omitted": True}
        for key, value in values.items()
    }


def make_preview(
    call: ToolCall, result: ToolResult, result_id: str, limit: int
) -> ToolResult:
    """生成与原 ToolResult 同类型的模型视图，成功状态和错误类型绝不改写。"""
    output = result.output
    try:
        value = json.loads(call.arguments)
        arguments = value if isinstance(value, dict) else {}
    except ValueError:
        arguments = {}
    base: dict[str, Any] = {
        "result_id": result_id,
        "tool": call.name,
        "omitted": True,
        "original_chars": len(json_text(result.model_dump(mode="json"))),
        "read_more": {
            "tool": "read_tool_result",
            "arguments": {"result_id": result_id, "section": "output", "offset": 0},
        },
    }
    metadata: dict[str, Any] = {}
    text_budget = max(300, limit // 2)
    while True:
        payload = dict(base)
        if call.name in {"run_tests", "submit_fix"} and isinstance(output, dict):
            execution = output.get("test_result", output)
            if isinstance(execution, dict):
                metadata = bounded_metadata(
                    {k: v for k, v in execution.items() if k != "output"}
                )
                payload["test_result"] = metadata
                payload["excerpts"] = test_excerpt(
                    str(execution.get("output", "")), text_budget
                )
                if execution.get("output_log"):
                    payload["read_test_log"] = {
                        "result_id": result_id,
                        "section": "test_log",
                        "offset": 0,
                    }
            if "message" in output:
                payload["message"] = str(output["message"])[:500]
        elif call.name == "read_review_file" and isinstance(output, dict):
            payload["evidence"] = bounded_metadata(
                {k: v for k, v in output.items() if k != "quote"}
            )
            quote, complete_line = line_prefix(
                str(output.get("quote", "")), text_budget
            )
            payload["quote_preview"] = quote
            payload["read_more"]["arguments"].update(section="quote", offset=len(quote))
            payload["quote_complete"] = len(quote) == len(str(output.get("quote", "")))
            payload["last_line_complete"] = complete_line
            payload["shown_start_line"] = output.get("start_line")
            payload["shown_end_line"] = int(output.get("start_line", 1)) + max(
                0, len(quote.splitlines()) - 1
            )
        elif call.name in {"get_review_diff", "get_fix_diff"} and isinstance(
            output, dict
        ):
            payload["metadata"] = bounded_metadata(
                {k: v for k, v in output.items() if k != "diff"}
            )
            text = str(output.get("diff", ""))
            # 优先在下一个 hunk 前结束；首个 hunk 自身过大时标明它只展示了一部分。
            boundaries = [m.start() for m in re.finditer(r"(?m)^@@", text)]
            ends = [n for n in boundaries[1:] if n <= text_budget]
            if ends:
                end = max(ends)
                fragment, complete_line = text[:end], True
            else:
                fragment, complete_line = line_prefix(text, text_budget)
                end = len(fragment)
            payload["diff_preview"] = fragment
            payload["read_more"]["arguments"]["section"] = "diff"
            payload["partial_hunk"] = end < len(text) and end not in boundaries
            payload["last_line_complete"] = complete_line and fragment.endswith("\n")
            payload["read_more"]["arguments"]["offset"] = len(fragment)
        elif call.name == "search_text" and isinstance(output, dict):
            payload["metadata"] = bounded_metadata(
                {k: v for k, v in output.items() if k != "matches"}
            )
            matches: list[Any] = []
            for item in output.get("matches", []):
                if len(json_text(matches + [item])) > text_budget:
                    break
                matches.append(item)
            payload["matches"] = matches
            payload["shown_matches"] = len(matches)
            payload["returned_matches"] = len(output.get("matches", []))
        else:
            text = output if isinstance(output, str) else json_text(output)
            fragment, complete_line = line_prefix(text, text_budget)
            payload["preview"] = fragment
            payload["preview_format"] = (
                "text" if isinstance(output, str) else "json_fragment"
            )
            payload["last_line_complete"] = complete_line
            if call.name == "read_file":
                payload["file"] = bounded_metadata(arguments)
                numbers = re.findall(r"(?m)^([0-9]+):", fragment)
                payload["shown_start_line"] = (
                    int(numbers[0]) if numbers else arguments.get("start_line", 1)
                )
                payload["shown_end_line"] = (
                    int(numbers[-1])
                    if numbers
                    else (
                        int(arguments.get("start_line", 1))
                        + max(0, len(fragment.splitlines()) - 1)
                    )
                )
            payload["read_more"]["arguments"]["offset"] = len(fragment)
        preview = ToolResult(ok=result.ok, error_type=result.error_type, output=payload)
        if len(json_text(preview.model_dump(mode="json"))) <= limit:
            return preview
        if text_budget <= 100:
            # 即使元数据异常巨大，也保留状态和可回读引用，不声称展示了完整证据。
            return ToolResult(ok=result.ok, error_type=result.error_type, output=base)
        text_budget //= 2
