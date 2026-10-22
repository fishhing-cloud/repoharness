"""保存通用运行记录；不解释 diff、finding 或修复是否成功。"""

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from repoharness.contracts import Message, RunResult, TaskMode, ToolCall, ToolResult
from repoharness.sessions.artifacts import atomic_write, write_json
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
        self._answers: dict[int, str] = {}
        (self.run_dir / "turns").mkdir(exist_ok=True)  # 初始化turn文件夹
        write_json(self.run_dir / "run-config.json", dict(configuration))  # 初始化一个run-config.json
        self._save_session("ready", "session_started", [])  # 存当前状态, session.json
        self._record("session_started")  # 记录发生历史, events.jsonl

    def _record(self, event: str, **details: Any) -> None:
        """向公共事件日志追加时间、模式、轮次和事件关联字段。"""
        self.workspace.record(
            {
                "event": event,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "task_mode": self.mode,
                "turn": self.turn,
                **details,
            }
        )

    def _save_session(self, status: str, phase: str, messages: Sequence[Message]) -> None:
        """保存当前消息和执行阶段；执行中状态不能冒充已完成，也不代表可自动恢复。"""
        write_json(
            self.run_dir / "session.json",
            {
                "schema_version": 1,
                "task_mode": self.mode,
                "turn": self.turn,
                "status": status,
                "phase": phase,
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "messages": [message.model_dump(mode="json") for message in messages],
            },
        )

    def checkpoint(self, phase: str, messages: Sequence[Message]) -> None:
        """接收 Loop 的通用边界通知，持久化用户输入、模型回复及配对后的工具结果。"""
        if phase == "turn_started":
            self.turn += 1
        self._save_session("running", phase, messages)
        self._record(phase, message_count=len(messages))

    def observe_tool(self, call: ToolCall, result: ToolResult) -> None:
        """记录真实工具参数和观察结果，既保存成功也保存失败，不依赖 ReviewSession。"""
        self._record(
            "tool_observation",
            tool_call_id=call.id,
            tool=call.name,
            arguments=call.arguments,
            result=result.model_dump(mode="json"),
        )

    def finish(self, result: RunResult) -> None:
        """保存最新完整结果和独立逐轮快照，累计回答在 clear 之后仍然保留。"""
        payload = result.model_dump(mode="json")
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
