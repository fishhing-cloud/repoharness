"""编排一次审查的证据、提交与报告，不负责模型请求或 Agent 主循环。"""

from collections.abc import Sequence
from typing import Any

from pydantic import ValidationError

from repoharness.contracts import Message, RunResult, ToolCall, ToolResult
from repoharness.execution.result import ExecutionResult
from repoharness.review.evidence import EvidenceStore
from repoharness.review.report import render_report
from repoharness.review.schemas import CodeEvidence, ReviewSide, SubmitFindingsArgs
from repoharness.review.snapshot import ReviewSnapshot, relative_path
from repoharness.review.validation import validate_findings
from repoharness.sessions.artifacts import atomic_write, write_json
from repoharness.tools.base import ToolError
from repoharness.workspaces.diffs import compare_versions, explicit_versions


class ReviewSession:
    """保存单个固定版本任务；有效提交生成报告，模型自由文本不能代替提交。"""

    def __init__(self, snapshot: ReviewSnapshot) -> None:
        """创建工件并保存输入快照，未提交时明确标记 pending 而不是没有问题。"""
        self.snapshot = snapshot
        self.evidence = EvidenceStore(snapshot)
        self.scope_seen = False
        self.diff_paths_read: set[str] = set()
        self.submission: SubmitFindingsArgs | None = None
        self.revision = 0
        self.status = "pending"
        self.test_runs: list[ExecutionResult] = []
        self.tool_errors: list[str] = []
        self.run_dir = snapshot.head.run_dir
        write_json(self.run_dir / "review-input.json", snapshot.metadata())
        self.save()

    def get_diff(
        self,
        from_version: str | None = None,
        to_version: str | None = None,
        *,
        path: str | None = None,
        offset: int = 0,
        max_chars: int = 3000,
        limit: int = 20,
    ) -> dict[str, Any]:
        """默认查看任务差异；显式成对版本只做已登记树的辅助比较。"""
        if explicit_versions(from_version, to_version):
            assert from_version is not None and to_version is not None
            return compare_versions(
                self.snapshot.head,
                from_version,
                to_version,
                path=path,
                offset=offset,
                max_chars=max_chars,
                other=self.snapshot.base,
            )
        data = self._task_diff(path, offset, limit, max_chars)
        data.update(
            comparison_kind="task",
            from_version=data["base_version"],
            to_version=data["head_version"],
            version_kind="git_tree",
            offset=offset,
        )
        return data

    def _task_diff(
        self, path: str | None, offset: int, limit: int, max_chars: int
    ) -> dict[str, Any]:
        """无 path 时分页列变更文件；指定 path 后分页读取该文件的固定 diff。"""
        self.snapshot.assert_unchanged()
        self.snapshot.ensure_changes()
        self.scope_seen = True
        versions = {
            "base_version": self.snapshot.base_version,
            "head_version": self.snapshot.head_version,
        }
        if path is None:
            changes = list(self.snapshot.changes.values())
            selected = changes[offset : offset + limit]
            next_offset = offset + len(selected)
            return {
                **versions,
                "changed_files": [item.metadata() for item in selected],
                "total_files": len(changes),
                "next_offset": next_offset if next_offset < len(changes) else None,
                "hint": "用 path 读取目标文件 diff；next_offset 用于本列表继续翻页。",
            }
        name = relative_path(path)
        change = self.snapshot.changes.get(name)
        if change is None:
            raise ToolError("not_changed_file", "该文件不在固定审查 diff 中，请先查看变更列表。")
        if offset > len(change.diff):
            raise ToolError(
                "invalid_diff_offset", "offset 超出 diff 长度，请从 0 或下一页位置读取。"
            )
        text = change.diff[offset : offset + max_chars]
        self.diff_paths_read.add(name)
        next_offset = offset + len(text)
        return {
            **versions,
            **change.metadata(),
            "diff": text,
            "next_offset": next_offset if next_offset < len(change.diff) else None,
        }

    def read_evidence(
        self, side: ReviewSide, path: str, start: int, end: int | None
    ) -> CodeEvidence:
        """签发读取证据并保存原文，恢复和复盘不依赖模型自己复述代码。"""
        record = self.evidence.read(side, path, start, end)
        write_json(
            self.run_dir / "review-evidence.json",
            [item.model_dump() for item in self.evidence.records.values()],
        )
        return record

    def submit(self, submission: SubmitFindingsArgs) -> dict[str, Any]:
        """原子校验完整候选集合；失败不会把不合法 finding 保存为有效报告。"""
        if not self.scope_seen:
            raise ToolError("review_not_started", "请先用 git_diff 查看审查范围。")
        if self.snapshot.changes and not self.diff_paths_read:
            raise ToolError(
                "diff_not_read", "请至少读取一个变更文件的 diff；报告会列出实际覆盖范围。"
            )
        validate_findings(submission, self.snapshot, self.evidence, self.diff_paths_read)
        self.submission = submission.model_copy(deep=True)
        self.revision += 1
        self.status = "submitted"
        self.save()
        return {
            "accepted": True,
            "submission_revision": self.revision,
            "finding_count": len(submission.findings),
            "report_json": str(self.run_dir / "findings.json"),
            "report_markdown": str(self.run_dir / "report.md"),
            "note": "已通过结构和证据检查；未判断问题语义正确性。",
        }

    def validate_completion(self, messages: Sequence[Message]) -> str | None:
        """只接受最近一次成功提交；失败提交后的自由文本不能沿用旧报告冒充完成。"""
        try:
            self.snapshot.assert_unchanged()
        except (ToolError, OSError) as error:
            return str(error)
        last_call: str | None = None
        for message in reversed(messages):
            if message.role == "assistant":
                calls = [call for call in message.tool_calls if call.name == "submit_findings"]
                if calls:
                    last_call = calls[-1].id
                    break
        if self.submission is not None and last_call is not None:
            for message in reversed(messages):
                if message.role == "tool" and message.tool_call_id == last_call:
                    result = message.content
                    if (
                        isinstance(result, ToolResult)
                        and result.ok
                        and isinstance(result.output, dict)
                        and result.output.get("submission_revision") == self.revision
                    ):
                        return None
                    break
        return (
            "尚未收到最近一次有效的 submit_findings。请读取固定 diff 和代码证据，"
            "修正工具反馈后提交；即使没有问题，也需要提交 findings=[] 和审查说明。"
        )

    def observe_tool(self, call: ToolCall, result: ToolResult) -> None:
        """仅记录真实工具返回的测试状态；模型文字或参数失败不能被当成测试通过。"""
        if not result.ok:
            self.tool_errors.append(result.error_type or "unknown_error")
        if call.name == "run_tests":
            try:
                self.test_runs.append(ExecutionResult.model_validate(result.output))
            except ValidationError:
                pass  # 环境/参数/审计失败可能没有容器记录，不伪造测试执行成功。

    def save(self, result: RunResult | None = None) -> None:
        """保存结构化 finding 与模板报告，保留未提交、失败、中断及验证未完成的状态。"""
        limitations = [
            "目录快照以 Git tree ID 固定代码版本；目录输入不解析 Git ref。",
            "只检查明显的同位置同标题重复，不提供完整的语义去重。",
        ]
        if self.snapshot.head_commit is not None:
            limitations[0] = (
                "Git 起点以 commit SHA 固定，当前代码与测试绑定排除 .git 的 Git tree ID。"
            )
        limitations.extend(
            change.path + "：" + change.limitation
            for change in self.snapshot.changes.values()
            if change.limitation is not None
        )
        if self.submission is not None:
            limitations.extend(self.submission.limitations)
        data: dict[str, Any] = {
            "schema_version": 1,
            "task": self.snapshot.metadata(),
            "status": self.status,
            "submission_revision": self.revision,
            "summary": self.submission.summary if self.submission else "尚未收到有效审查提交。",
            "findings": (
                [finding.model_dump() for finding in self.submission.findings]
                if self.submission
                else []
            ),
            "evidence": [item.model_dump() for item in self.evidence.records.values()],
            "diff_paths_read": sorted(self.diff_paths_read),
            "test_runs": [test.model_dump() for test in self.test_runs],
            "tool_errors": self.tool_errors,
            "limitations": limitations,
            "correctness_evaluation": "not_performed",
        }
        if result is not None:
            inputs = [usage.input_tokens for usage in result.usages]
            outputs = [usage.output_tokens for usage in result.usages]
            data["runtime"] = {
                "status": result.status,
                "rounds": result.rounds,
                **result.tool_metrics(),
                "input_tokens": sum(x for x in inputs if x is not None)
                if inputs and all(x is not None for x in inputs)
                else None,
                "output_tokens": sum(x for x in outputs if x is not None)
                if outputs and all(x is not None for x in outputs)
                else None,
                "error": result.error,
            }
        write_json(self.run_dir / "findings.json", data)
        atomic_write(self.run_dir / "report.md", render_report(data))

    def finish(self, result: RunResult) -> None:
        """只保存审查业务状态和报告；公共消息与运行结果交给 SessionRecorder。"""
        self.status = result.status
        self.save(result)
