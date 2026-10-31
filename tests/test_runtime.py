import json

import pytest
from repoharness.contracts import ModelResponse, RuntimeConfig, ToolCall, ToolDefinition
from repoharness.runtime.loop import AgentRuntime
from repoharness.tools.registry import ToolRegistry
from tests.fakes import ScriptedModel


class EchoTool:
    definition = ToolDefinition(
        name="echo",
        description="Echo a value",
        parameters={"type": "object", "properties": {"value": {"type": "string"}}},
    )

    def __init__(self):
        self.values = []

    def invoke(self, arguments):
        self.values.append(arguments["value"])
        return arguments["value"]


def tool_response(*calls):
    return ModelResponse(tool_calls=list(calls), finish_reason="tool_calls")


def echo_call(call_id="one", value="hello"):
    return ToolCall(id=call_id, name="echo", arguments=json.dumps({"value": value}))


def make_runtime(responses, tools=(), config=None):
    model = ScriptedModel(responses)
    runtime = AgentRuntime(model, ToolRegistry(tools), system_prompt="system", config=config)
    return runtime, model


def test_final_text_needs_one_round_and_no_tools():
    runtime, model = make_runtime([ModelResponse(content="answer")])
    result = runtime.run("question")
    assert (result.status, result.rounds, result.tool_counts) == ("completed", 1, 0)
    assert result.final_text == "answer"
    assert [m.role for m in model.requests[0][0]] == ["system", "user"]


def test_tool_observation_is_sent_back_on_next_round():
    tool = EchoTool()
    runtime, model = make_runtime(
        [tool_response(echo_call()), ModelResponse(content="done")], [tool]
    )
    result = runtime.run("use echo")
    assert result.status == "completed"
    assert tool.values == ["hello"]
    second_request = model.requests[1][0]
    assert [m.role for m in second_request] == ["system", "user", "assistant", "tool"]
    assert second_request[-1].tool_call_id == "one"
    assert second_request[-1].content.model_dump(mode="json") == {
        "ok": True,
        "output": "hello",
        "error_type": None,
    }


def test_multiple_tools_execute_in_order_before_next_model_turn():
    tool = EchoTool()
    runtime, model = make_runtime(
        [
            tool_response(echo_call("a", "first"), echo_call("b", "second")),
            ModelResponse(content="done"),
        ],
        [tool],
    )
    result = runtime.run("two calls")
    assert result.tool_counts == 2
    assert tool.values == ["first", "second"]
    assert [m.tool_call_id for m in model.requests[1][0][-2:]] == ["a", "b"]


@pytest.mark.parametrize("arguments", ["{broken", "[]", "null"])
def test_bad_json_becomes_feedback_and_model_can_recover(arguments):
    runtime, model = make_runtime(
        [
            tool_response(ToolCall(id="bad", name="echo", arguments=arguments)),
            tool_response(echo_call("good")),
            ModelResponse(content="recovered"),
        ],
        [EchoTool()],
    )
    result = runtime.run("recover")
    assert result.status == "completed"
    assert (
        model.requests[1][0][-1].content.model_dump(mode="json")["error_type"]
        == "invalid_arguments"
    )


def test_unknown_tool_becomes_feedback():
    runtime, model = make_runtime(
        [tool_response(ToolCall(id="x", name="missing")), ModelResponse(content="done")]
    )
    assert runtime.run("question").status == "completed"
    assert model.requests[1][0][-1].content.model_dump(mode="json")["error_type"] == "unknown_tool"


def test_tool_exception_becomes_feedback():
    class BrokenTool(EchoTool):
        def invoke(self, arguments):
            raise RuntimeError("broken")

    runtime, model = make_runtime(
        [tool_response(echo_call()), ModelResponse(content="done")], [BrokenTool()]
    )
    assert runtime.run("question").status == "completed"
    assert (
        model.requests[1][0][-1].content.model_dump(mode="json")["error_type"] == "execution_error"
    )


def test_round_limit_stops_repeating_model():
    runtime, model = make_runtime(
        [tool_response(echo_call("a")), tool_response(echo_call("b"))],
        [EchoTool()],
        RuntimeConfig(max_rounds=2),
    )
    result = runtime.run("question")
    assert result.status == "round_limit"
    assert len(model.requests) == 2
    assert result.messages[-1].role == "tool"


def test_tool_limit_preserves_observations_for_entire_batch():
    tool = EchoTool()
    runtime, model = make_runtime(
        [tool_response(echo_call("a", "first"), echo_call("b", "second"))],
        [tool],
        RuntimeConfig(max_tool_calls=1),
    )
    result = runtime.run("question")
    assert result.status == "tool_limit"
    assert tool.values == ["first"]
    assert len(model.requests) == 1
    assert [m.tool_call_id for m in result.messages[-2:]] == ["a", "b"]
    assert result.messages[-1].content.model_dump(mode="json")["error_type"] == "tool_limit"


def test_provider_error_preserves_history():
    runtime, _ = make_runtime([])
    result = runtime.run("question")
    assert result.status == "model_error"
    assert [m.role for m in result.messages] == ["system", "user"]


def test_duplicate_call_ids_are_rejected_before_execution():
    tool = EchoTool()
    runtime, _ = make_runtime([tool_response(echo_call("x"), echo_call("x"))], [tool])
    assert runtime.run("question").status == "model_error"
    assert tool.values == []


def test_reused_id_across_rounds_is_rejected():
    tool = EchoTool()
    runtime, _ = make_runtime(
        [tool_response(echo_call("x")), tool_response(echo_call("x"))], [tool]
    )
    assert runtime.run("question").status == "model_error"
    assert len(tool.values) == 1


def test_truncated_response_does_not_execute_tools():
    tool = EchoTool()
    runtime, _ = make_runtime(
        [ModelResponse(tool_calls=[echo_call()], finish_reason="length")],
        [tool],
        RuntimeConfig(max_rounds=1),
    )
    assert runtime.run("question").status == "model_incomplete"
    assert tool.values == []


def test_empty_final_answer_is_not_success():
    runtime, _ = make_runtime([ModelResponse(content=" ")])
    assert runtime.run("question").status == "model_incomplete"


def test_reusing_runtime_starts_a_fresh_conversation():
    runtime, model = make_runtime([ModelResponse(content="first"), ModelResponse(content="second")])
    runtime.run("one")
    result = runtime.run("two")
    assert len(model.requests[1][0]) == 2
    assert result.messages[1].content == "two"


def test_model_cannot_mutate_runtime_history():
    class MutatingModel:
        def complete(self, messages, tools):
            messages[0].content = "changed"
            return ModelResponse(content="done")

    runtime = AgentRuntime(MutatingModel(), ToolRegistry(), system_prompt="original")
    assert runtime.run("question").messages[0].content == "original"


def test_interrupted_batch_keeps_paired_results():
    class InterruptingTool(EchoTool):
        def invoke(self, arguments):
            raise KeyboardInterrupt

    runtime, _ = make_runtime([tool_response(echo_call("a"), echo_call("b"))], [InterruptingTool()])
    result = runtime.run("question")
    assert result.status == "interrupted"
    assert [m.tool_call_id for m in result.messages[-2:]] == ["a", "b"]


def test_blank_prompt_is_configuration_error():
    runtime, _ = make_runtime([])
    with pytest.raises(ValueError):
        runtime.run(" ")


def test_tool_finish_reason_without_calls_is_not_success():
    runtime, _ = make_runtime([ModelResponse(finish_reason="tool_calls")])
    assert runtime.run("question").status == "model_error"


def test_filtered_response_cannot_be_reported_as_complete():
    runtime, _ = make_runtime([ModelResponse(content="partial", finish_reason="content_filter")])
    assert runtime.run("question").status == "model_incomplete"


def test_invalid_response_still_accounts_reported_usage():
    from repoharness.contracts import TokenUsage

    runtime, _ = make_runtime(
        [ModelResponse(finish_reason="length", usage=TokenUsage(input_tokens=15, output_tokens=3))],
        config=RuntimeConfig(max_rounds=1),
    )
    result = runtime.run("question")
    assert result.usages[0].input_tokens == 15
    assert result.usages[0].output_tokens == 3
