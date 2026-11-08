"""保存通用运行记录；不解释 diff、finding 或修复是否成功。"""

import json
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any, Never

from repoharness.contracts import Message, ModelResponse, RunResult, TaskMode, ToolCall, ToolResult
from repoharness.execution.config import TaskConfig
from repoharness.sessions.artifacts import atomic_write, write_json
from repoharness.workspaces.copy_workspace import TaskWorkspace


def _reject_constant(value: str) -> Never:
    """日志参数拒绝非标准 JSON 常量，保留原始无效参数供排错。"""
    raise ValueError("Non-finite JSON constant")


def export_arguments(raw: str) -> dict[str, Any]:
    """只展开工具参数外层 JSON；非法参数保留原文，不改变模型和执行层的输入。"""
    if len(raw) > 64000:
        return {"arguments": None, "raw_arguments": raw, "arguments_error": "too_large"}
    try:
        value = json.loads(raw, parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        return {"arguments": None, "raw_arguments": raw, "arguments_error": "invalid_json"}
    if not isinstance(value, dict):
        return {"arguments": None, "raw_arguments": raw, "arguments_error": "expected_object"}
    return {"arguments": value}


def export_messages(messages: Sequence[Message]) -> list[dict[str, Any]]:
    """工具结果由 Pydantic 自然导出为对象；这里只整理参数，不猜测文件原文。"""
    exported = [message.model_dump(mode="json") for message in messages]
    for item in exported:
        for call in item["tool_calls"]:
            call.update(export_arguments(call["arguments"]))
    return exported


def export_response(response: ModelResponse) -> dict[str, Any]:
    """截断响应只作为审计数据导出，参数展开供阅读，不作为可执行调用重新加载。"""
    data = response.model_dump(mode="json")
    for call in data["tool_calls"]:
        call.update(export_arguments(call["arguments"]))
    return data


class SessionRecorder:
    """在副本之外保存过程快照和逐轮结果，各模式复用同一套持久化逻辑。"""

    def __init__(
        self, workspace: TaskWorkspace, mode: TaskMode, configuration: Mapping[str, Any]
    ) -> None:
        """创建通用工件；configuration 由应用明确挑选字段，不能传入完整 Settings。"""
        self.workspace = workspace
        self.mode = mode
        self.run_dir = workspace.run_dir
        self.turn = 0
        self.round = 0
        self._answers: dict[int, str] = {}
        self.configuration = dict(configuration)
        (self.run_dir / "turns").mkdir(exist_ok=True)  # 初始化turn文件夹
        write_json(
            self.run_dir / "run-config.json", self.configuration
        )  # 初始化一个run-config.json
        self._save_session("ready", "session_started", [])  # 存当前状态, session.json
        self._record("session_started")  # 记录发生历史, events.jsonl

    def _record(self, event: str, **details: Any) -> None:
        """直接组装完整事件，模式和轮次只读取记录器自身状态，不向工作区同步。"""
        self.workspace.record(
            {
                "event": event,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "run_id": self.run_dir.name,
                "task_mode": self.mode,
                "turn": self.turn,
                "round": self.round,
                **details,
            }
        )

    def _save_session(
        self,
        status: str,
        phase: str,
        messages: Sequence[Message],
        *,
        result: RunResult | None = None,
    ) -> None:
        """保存当前消息和执行阶段；执行中状态不能冒充已完成，也不代表可自动恢复。"""
        write_json(
            self.run_dir / "session.json",
            {
                "schema_version": 3,
                "run_id": self.run_dir.name,
                "task_mode": self.mode,
                "turn": self.turn,
                "round": self.round,
                "status": status,
                "phase": phase,
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "messages": export_messages(messages),
                **(result.tool_metrics() if result is not None else {}),
                **({"reliability": result.reliability_metrics()} if result is not None else {}),
                "context_metrics": result.context_metrics.model_dump()
                if result is not None and result.context_metrics is not None else None,
            },
        )

    def checkpoint(self, phase: str, messages: Sequence[Message], round_number: int) -> None:
        """接收 Loop 的真实 round；新用户输入增加 turn，每轮模型请求前更新 round。"""
        if phase == "turn_started":
            self.turn += 1
        self.round = round_number
        self._save_session("running", phase, messages)
        self._record(phase, message_count=len(messages))

    def observe_tool(self, call: ToolCall, result: ToolResult) -> None:
        """统一记录所有工具的参数与结果，不解析某个工具的专有输出。"""
        self._record(
            "tool_observation",
            tool_call_id=call.id,
            tool=call.name,
            **export_arguments(call.arguments),
            result=result.model_dump(mode="json"),
        )

    def observe_context(self, event: str, details: dict[str, Any]) -> None:
        """记录发送视图和原文引用；估算值明确区别于模型的实际 usage。"""
        self._record(event, **details)

    def observe_model(self, event: str, details: dict[str, Any]) -> None:
        """记录每次请求、失败和恢复；残缺响应独立落盘，绝不放入下一轮可执行历史。"""
        data = dict(details)
        if event == "model_incomplete":
            response = ModelResponse.model_validate(data.pop("response"))
            directory = self.run_dir / "incomplete-responses"
            directory.mkdir(exist_ok=True)
            path = directory / f"{self.mode}-turn-{self.turn:04d}-round-{self.round:04d}.json"
            write_json(path, export_response(response))
            raw_calls = (
                response.provider_metadata.get("openai", {})
                .get("incomplete_message", {})
                .get("tool_calls")
            )
            anthropic_blocks = response.provider_metadata.get("anthropic", {}).get("content")
            discarded = len(response.tool_calls)
            if isinstance(raw_calls, list):
                discarded = len(raw_calls)
            elif isinstance(anthropic_blocks, list):
                discarded = sum(block.get("type") == "tool_use" for block in anthropic_blocks)
            data.update(
                response_path=str(path),
                finish_reason=response.finish_reason,
                tool_calls_discarded=discarded,
                usage=response.usage.model_dump(mode="json"),
            )
        self._record(event, **data)

    def record_environment(self, config: TaskConfig, details: dict[str, Any]) -> None:
        """环境按需就绪后更新实际执行配置，并记录当时的 turn 和 round。"""
        self.configuration["execution"] = config.model_dump(mode="json")
        self.configuration["environment"] = details
        write_json(self.run_dir / "run-config.json", self.configuration)
        self._record("environment_" + details["status"], **details)

    def finish(self, result: RunResult) -> None:
        """保存最新完整结果和独立逐轮快照，累计回答在 clear 之后仍然保留。"""
        self.round = result.rounds
        payload = result.model_dump(mode="json", exclude={"messages", "incomplete_responses"})
        payload.update(
            schema_version=3,
            run_id=self.run_dir.name,
            task_mode=self.mode,
            turn=self.turn,
            messages=export_messages(result.messages),
            incomplete_responses=[export_response(item) for item in result.incomplete_responses],
            reliability=result.reliability_metrics(),
            context_metrics=result.context_metrics.model_dump() if result.context_metrics else None,
        )
        write_json(self.run_dir / "turns" / f"{self.turn:04d}.json", payload)
        write_json(self.run_dir / "run.json", payload)
        self._save_session(result.status, "turn_finished", result.messages, result=result)
        answer = result.final_text or "本轮未产生最终回答，请查看运行状态和事件记录。"
        lines = [f"## 第 {self.turn} 轮", "", f"运行状态：{result.status}", "", answer]
        rate = f"{result.tool_success_rate:.2%}" if result.tool_success_rate is not None else "N/A"
        lines.extend(
            [
                "",
                f"模型轮数：{result.rounds}；工具调用：{result.tool_counts}；"
                f"工具成功：{result.tool_success_count}/{result.tool_counts}（{rate}）。",
                f"请求恢复统计：{result.reliability_metrics()}；"
                "失败请求缺少 usage 时费用未知，不作为零消耗。",
            ]
        )
        if result.context_metrics is not None:
            lines.extend(["", f"上下文预算统计（估算）：{result.context_metrics.model_dump()}"])
        if result.error:
            lines.extend(["", "停止原因：" + result.error])
        self._answers[self.turn] = "\n".join(lines)
        atomic_write(
            self.run_dir / "result.md",
            "# RepoHarness 会话结果\n\n"
            + f"任务模式：{self.mode}\n\n"
            + "\n\n".join(self._answers.values())
            + "\n",
        )
        self._record(
            "turn_finished",
            status=result.status,
            rounds=result.rounds,
            **result.tool_metrics(),
            reliability=result.reliability_metrics(),
            context_metrics=result.context_metrics.model_dump() if result.context_metrics else None,
        )
