"""离线验证预算收尾提醒的时机、剩余计数及工具消息配对。"""

from repoharness.contracts import ModelResponse, RuntimeConfig
from tests.test_runtime import EchoTool, echo_call, make_runtime, tool_response


def test_wrapup_notices_are_sent_once_at_twenty_and_ten_remaining():
    """64轮任务只新增两条提醒，携带真实剩余预算，且不拆开工具调用与结果。"""
    runtime, model = make_runtime(
        [tool_response(echo_call(str(i))) for i in range(63)]
        + [ModelResponse(content="done")],
        [EchoTool()],
        RuntimeConfig(max_rounds=64, max_tool_calls=128),
    )
    result = runtime.run("review this repository")
    assert result.status == "completed" and result.rounds == 64
    notices = [
        m.content for m in result.messages
        if m.role == "user" and "【任务预算提醒】" in m.content
    ]
    assert len(notices) == 2
    assert "剩余模型请求20轮" in notices[0]
    assert "剩余可执行工具调用84次" in notices[0]
    assert "剩余模型请求10轮" in notices[1]
    assert "剩余可执行工具调用74次" in notices[1]
    assert "停止扩展调查新问题" in notices[1]
    for request_index, notice in [(44, notices[0]), (54, notices[1])]:
        messages = model.requests[request_index][0]
        assert messages[-1].content == notice
        assert messages[-2].role == "tool"
        assert messages[-3].role == "assistant"
        assert messages[-2].tool_call_id == messages[-3].tool_calls[0].id
    assert result.tool_counts == 63


def test_short_run_does_not_receive_wrapup_notices_or_extra_rounds():
    """少于10轮的短任务不触发提醒，也不延长原有停止上限。"""
    runtime, model = make_runtime(
        [tool_response(echo_call(str(i))) for i in range(3)],
        [EchoTool()],
        RuntimeConfig(max_rounds=3),
    )
    result = runtime.run("short task")
    assert result.status == "round_limit" and len(model.requests) == 3
    assert [m.content for m in result.messages if m.role == "user"] == ["short task"]
