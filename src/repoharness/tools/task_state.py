"""查询已读来源并记录模型工作笔记；两类任务共享同一个工具。"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from repoharness.context.schemas import ProgressItem
from repoharness.context.state import TaskContextState
from repoharness.contracts import ToolDefinition


class TaskStateArgs(BaseModel):
    """不传 items 时仅查询；来源和笔记不提供修改工具权限或测试状态的字段。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    items: list[ProgressItem] = Field(default_factory=list, max_length=8)
    path: str | None = Field(default=None, max_length=4096)
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=8, ge=1, le=8)


class TaskStateTool:
    """固定已经取得的证据，帮助模型复用材料和在提交失败后修正字段。"""

    def __init__(self, state: TaskContextState) -> None:
        """绑定运行时使用的同一份状态，避免更新与发送视图各自保存一份。"""
        self.state = state

    @property
    def definition(self) -> ToolDefinition:
        """声明来源分页与笔记更新规则，模型笔记始终独立于实际验证结论。"""
        return ToolDefinition(
            name="task_state",
            description=(
                "Query all observed sources and stored notes with offset/limit pagination. "
                "Use optional path to filter sources. "
                "Use items to upsert issue hypotheses or fix notes by id; source_ids may be "
                "registered source/evidence/result IDs. Pin relevant sources before investigation. "
                "Investigating/confirmed are model beliefs, not verified findings or tests. "
                "Resolve or dismiss old notes to release pins. "
                "This tool never submits or edits files."
            ),
            parameters=TaskStateArgs.model_json_schema(),
        )

    def invoke(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """先原子校验笔记，再分页返回本会话材料与待修正的提交反馈。"""
        args = TaskStateArgs.model_validate(arguments)
        updated = self.state.update_notes(args.items)
        progress = self.state.file_progress(args.path)
        notes = list(self.state.notes.values())
        return {
            **updated,
            **self.state.sources.inspect(args.path, args.offset, args.limit),
            "file_progress": progress[args.offset : args.offset + args.limit],
            "file_progress_total": len(progress),
            "stored_notes": [
                note.model_dump() for note in notes[args.offset : args.offset + args.limit]
            ],
            "notes_total": len(notes),
            "notes_next_offset": args.offset + args.limit
            if args.offset + args.limit < len(notes)
            else None,
            "pending_submission": self.state.pending_submission,
        }
