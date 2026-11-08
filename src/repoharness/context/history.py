"""识别完整的模型调用与工具结果批次，保留协议配对。"""

from collections.abc import Sequence

from repoharness.contracts import Message, ToolCall


def completed_batches(messages: Sequence[Message]) -> list[list[tuple[int, ToolCall]]]:
    """仅收录紧跟在 assistant 调用后的完整结果批次，返回工具消息索引。"""
    batches: list[list[tuple[int, ToolCall]]] = []
    for index, message in enumerate(messages):
        if message.role != "assistant" or not message.tool_calls:
            continue
        calls = {call.id: call for call in message.tool_calls}
        if len(calls) != len(message.tool_calls):
            continue
        batch: list[tuple[int, ToolCall]] = []
        for result_index in range(index + 1, min(len(messages), index + 1 + len(calls))):
            result = messages[result_index]
            call = calls.pop(result.tool_call_id or "", None)
            if result.role != "tool" or call is None:
                break
            batch.append((result_index, call))
        if len(batch) == len(message.tool_calls):
            batches.append(batch)
    return batches
