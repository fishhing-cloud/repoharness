"""保存通用运行记录；不解释 diff、finding 或修复是否成功。"""

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from repoharness.contracts import Message, RunResult, TaskMode, ToolCall, ToolResult
from repoharness.sessions.artifacts import atomic_write, write_json
from repoharness.sessions.serialization import (
    export_arguments,
    export_messages,
    export_tool_result,
)
from repoharness.workspaces.copy_workspace import TaskWorkspace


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
        (self.run_dir / "turns").mkdir(exist_ok=True)  # 初始化turn文件夹
        write_json(self.run_dir / "run-config.json", dict(configuration))  # 初始化一个run-config.json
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

    def _save_session(self, status: str, phase: str, messages: Sequence[Message]) -> None:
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
            result=export_tool_result(result),
        )

    def finish(self, result: RunResult) -> None:
        """保存最新完整结果和独立逐轮快照，累计回答在 clear 之后仍然保留。"""
        self.round = result.rounds
        payload = result.model_dump(mode="json", exclude={"messages"})
        payload.update(
            schema_version=3,
            run_id=self.run_dir.name,
            task_mode=self.mode,
            turn=self.turn,
            messages=export_messages(result.messages),
        )
        write_json(self.run_dir / "turns" / f"{self.turn:04d}.json", payload)
        write_json(self.run_dir / "run.json", payload)
        self._save_session(result.status, "turn_finished", result.messages)
        answer = result.final_text or "本轮未产生最终回答，请查看运行状态和事件记录。"
        lines = [f"## 第 {self.turn} 轮", "", f"运行状态：{result.status}", "", answer]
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
            tool_calls=result.tool_counts,
        )
