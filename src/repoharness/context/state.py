"""从真实工具观察提取有界任务状态，供下一次请求参考。"""

import json
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import ValidationError

from repoharness.context.resources import ObservedSources
from repoharness.context.schemas import ProgressItem
from repoharness.contracts import ToolCall, ToolResult
from repoharness.execution.result import ExecutionResult
from repoharness.tools.base import ToolError

STATE_ITEMS = 8


def _text(value: object, limit: int = 240) -> str | None:
    """限制仓库路径和日志等外部字段的长度。"""
    return value[:limit] if isinstance(value, str) else None


class TaskContextState:
    """当前会话的已观测事实。提交与证据的权威校验仍由各任务会话负责。"""

    def __init__(
        self, mode: Literal["normal", "fix", "review"], initial: Mapping[str, str]
    ) -> None:
        self.mode = mode
        self.initial = dict(initial)
        self.version = self.initial.get("workspace_version")
        self.reset()

    def reset(self) -> None:
        """清空会话观察，保留工作区最近一次已知版本。"""
        self.edited: dict[str, None] = {}
        self.test: dict[str, Any] | None = None
        self.submission: dict[str, Any] | None = None
        self.diff_pages: dict[tuple[str, int], dict[str, Any]] = {}
        self.evidence: dict[str, dict[str, Any]] = {}
        self.scope_requested = False
        self.scope_paths: set[str] = set()
        self.diff_totals: dict[str, int] = {}
        self.verified_version: str | None = None
        self.sources = ObservedSources(dict(self.initial, workspace_version=self.version or ""))
        self.notes: dict[str, ProgressItem] = {}
        self.submission_sources: set[str] = set()
        self.submission_call_id: str | None = None
        self.pending_submission: dict[str, Any] | None = None
        self.latest_test_call: str | None = None

    def observe(self, call: ToolCall, result: ToolResult) -> None:
        """只采纳已执行工具的结构化结果，并对测试和提交保留版本关系。"""
        data = result.output if isinstance(result.output, dict) else {}
        self.sources.observe(call, result)
        if call.name == "git_diff" and data.get("comparison_kind") == "versions":
            return  # 历史辅助比较不改变当前工作区状态，也不增加正式 Review 覆盖。

        if call.name == "run_tests":
            self.latest_test_call = call.id
        if call.name in {"submit_fix", "submit_findings"}:
            self._observe_submission(call, result, data)
            self.submission = {
                "accepted": result.ok and data.get("accepted") is True,
                "verification_status": data.get("verification_status"),
                "tests_passed": data.get("tests_passed"),
                "revision": data.get("submission_revision"),
                "finding_count": data.get("finding_count"),
                "workspace_version": _text(data.get("workspace_version")),
                "error_type": _text(result.error_type),
            }
        if self.mode == "fix":
            if call.name == "edit_file" and result.ok:
                self.version = _text(data.get("workspace_version"))
                path = _text(data.get("path"))
                if path is not None:
                    self.edited.pop(path, None)
                    self.edited[path] = None
            if call.name == "git_diff" and result.ok:
                self.version = _text(data.get("workspace_version")) or self.version
            if call.name == "run_tests":
                self._observe_test(result.output)
            elif call.name == "submit_fix":
                self.verified_version = (
                    _text(data.get("workspace_version"))
                    if result.ok
                    and data.get("accepted") is True
                    and data.get("tests_passed", True) is True
                    and data.get("verification_status") != "environment_blocked"
                    else None
                )
                if not result.ok:
                    self._observe_test(data.get("test_result"))
                elif data.get("environment_blockers"):
                    self._observe_test(data["environment_blockers"][-1])
        elif self.mode == "review" and result.ok:
            if call.name == "git_diff":
                self._observe_diff(call, data)
            elif call.name == "read_review_file":
                identifier = _text(data.get("id"))
                if identifier is not None:
                    self.evidence.pop(identifier, None)
                    self.evidence[identifier] = {
                        "evidence_id": identifier,
                        "path": _text(data.get("path")),
                        "side": _text(data.get("side")),
                        "snapshot_version": _text(data.get("snapshot_version")),
                        "start_line": data.get("start_line"),
                        "end_line": data.get("end_line"),
                    }

    def _observe_test(self, data: object) -> None:
        """只使用实际执行报告，区分收集、失败和通过。"""
        try:
            test = ExecutionResult.model_validate(data)
        except ValidationError:
            return
        if test.selection is not None and test.selection.collect_only:
            status = "collection_only"
        elif test.ok and test.exit_code == 0 and test.error_type is None:
            status = "passed"
        elif test.error_type in {"test_failed", "tests_failed"}:
            status = "failed"
        else:
            status = "execution_error"
        if not test.ok and test.workspace_version == self.verified_version:
            self.verified_version = None
        targets = test.selection.targets if test.selection is not None else []
        failure_excerpt = None
        if not test.ok and test.output:
            failure_line = next(
                (
                    line
                    for line in test.output.splitlines()
                    if line.startswith(("FAILED ", "ERROR "))
                ),
                test.output[-300:],
            )
            failure_excerpt = failure_line[:300]
        self.test = {
            "workspace_version": test.workspace_version,
            "status": status,
            "entry": _text(test.entry),
            "exit_code": test.exit_code,
            "error_type": _text(test.error_type),
            "failure_excerpt": failure_excerpt,
            "targets": [_text(target) for target in (targets or [])[:STATE_ITEMS]],
            "target_count": len(targets or []),
        }

    def _observe_diff(self, call: ToolCall, data: dict[str, Any]) -> None:
        """记录工具实际取得的 Diff 页，并与问题是否成立分开。"""
        if isinstance(data.get("changed_files"), list):
            self.scope_requested = True
            self.scope_paths.update(
                item["path"]
                for item in data["changed_files"]
                if isinstance(item, dict) and isinstance(item.get("path"), str)
            )
            return
        path = _text(data.get("path"))
        diff = data.get("diff")
        if path is None or not isinstance(diff, str):
            return
        args = json.loads(call.arguments)
        offset = args.get("offset", 0) if isinstance(args, dict) else 0
        if not isinstance(offset, int):
            return
        key = (path, offset)
        self.diff_pages.pop(key, None)
        self.diff_pages[key] = {"path": path, "start": offset, "end": offset + len(diff)}
        self.scope_paths.add(path)
        if data.get("next_offset") is None:
            self.diff_totals[path] = offset + len(diff)

    def _observe_submission(self, call: ToolCall, result: ToolResult, data: dict[str, Any]) -> None:
        """保存提交草稿摘要与具体失败字段，原始参数由结果存储提供回读。"""
        self.submission_call_id = call.id
        try:
            args = json.loads(call.arguments)
        except ValueError:
            args = {}
        args = args if isinstance(args, dict) else {}
        findings = args.get("findings", [])
        if isinstance(findings, str):
            # 仅为定位草稿中的证据解析，不改变实际执行参数及其校验结果。
            try:
                findings = json.loads(findings)
            except ValueError:
                findings = []
        findings = findings if isinstance(findings, list) else []
        self.submission_sources = set()
        for finding in findings:
            if not isinstance(finding, dict):
                continue
            references = finding.get("evidence_ids", [])
            if not isinstance(references, list):
                continue
            for reference in references:
                source = self.sources.aliases.get(str(reference))
                if source is not None and len(self.submission_sources) < 16:
                    self.submission_sources.add(source)
        accepted = result.ok and data.get("accepted") is True
        self.pending_submission = (
            None
            if accepted
            else {
                "tool": call.name,
                "error_type": result.error_type,
                "message": _text(data.get("message", result.output), 500),
                "issues": data.get("issues", [])[:8]
                if isinstance(data.get("issues"), list)
                else [],
                "draft_summary": _text(args.get("summary"), 600),
                "draft_finding_count": len(findings),
                "draft_titles": [
                    _text(f.get("title")) for f in findings[:8] if isinstance(f, dict)
                ],
            }
        )

    def bind_result(self, call_id: str, result_id: str) -> None:
        """登记来源原文与提交参数回读入口，ID 只来自本次运行的存储。"""
        self.sources.bind_result(call_id, result_id)
        if self.pending_submission is not None and call_id == self.submission_call_id:
            self.pending_submission["draft_arguments"] = {
                "result_id": result_id,
                "section": "arguments",
                "offset": 0,
            }

    def update_notes(self, items: list[ProgressItem]) -> dict[str, Any]:
        """原子更新模型工作笔记；来源必须已读且有效，活动候选和固定来源有总限额。"""
        updated = dict(self.notes)
        for item in items:
            sources = [
                self.sources.resolve(source, allow_stale=item.status in {"resolved", "dismissed"})
                for source in item.source_ids
            ]
            if item.status == "confirmed" and not sources:
                raise ToolError("missing_sources", "确认候选需要关联实际读取过的来源。")
            updated[item.id] = item.model_copy(update={"source_ids": list(dict.fromkeys(sources))})
        active = [n for n in updated.values() if n.status in {"investigating", "confirmed"}]
        if (
            len(updated) > 32
            or len(active) > 8
            or len({s for n in active for s in n.source_ids}) > 16
        ):
            raise ToolError("task_state_limit", "最多32条笔记、8个活动候选和16个活动来源。")
        self.notes = updated
        return {"updated": [item.id for item in items], "model_notes": self._notes()}

    def _notes(self) -> list[dict[str, Any]]:
        """明确笔记由模型撰写，失效来源保留并提示复核。"""
        active = [n for n in self.notes.values() if n.status in {"investigating", "confirmed"}]
        recent = [n for n in self.notes.values() if n.status not in {"investigating", "confirmed"}][
            -4:
        ]
        return [
            {
                **note.model_dump(),
                "needs_recheck": any(
                    self.sources.records[source]["stale"] for source in note.source_ids
                ),
            }
            for note in active + recent
        ]

    def file_progress(self, path: str | None = None) -> list[dict[str, Any]]:
        """合并已取得的 Diff 字符区间；取得原文与审查确认是不同状态。"""
        progress = []
        for name in sorted(self.scope_paths):
            if path is not None and path.casefold() not in name.casefold():
                continue
            ranges: list[list[int]] = []
            for page in sorted(
                (p for p in self.diff_pages.values() if p["path"] == name),
                key=lambda p: p["start"],
            ):
                if ranges and page["start"] <= ranges[-1][1]:
                    ranges[-1][1] = max(ranges[-1][1], page["end"])
                else:
                    ranges.append([page["start"], page["end"]])
            total = self.diff_totals.get(name)
            progress.append(
                {
                    "path": name,
                    "retrieved_ranges": ranges,
                    "retrieval_complete": total is not None and ranges == [[0, total]],
                    "review_confirmed": False,
                }
            )
        return progress

    def protected_calls(self) -> set[str]:
        """两类任务共用候选来源保护，旧版本测试与已关闭候选不持续占用正文。"""
        pinned = self.submission_sources | {
            source
            for note in self.notes.values()
            if note.status in {"investigating", "confirmed"}
            for source in note.source_ids
        }
        calls = self.sources.calls_for(pinned)
        if self.submission_call_id is not None:
            calls.add(self.submission_call_id)
        if self.latest_test_call is not None:
            source = self.sources.aliases.get(self.latest_test_call)
            if source is not None and not self.sources.records[source]["stale"]:
                calls.add(self.latest_test_call)
        return calls

    def snapshot(self, remaining_rounds: int | None = None) -> dict[str, Any]:
        """生成小型请求数据区块，测试旧版本始终显式标记为历史。"""
        pinned = self.submission_sources | {
            source
            for note in self.notes.values()
            if note.status in {"investigating", "confirmed"}
            for source in note.source_ids
        }
        state: dict[str, Any] = {
            "mode": self.mode,
            "model_notes": self._notes(),
            "pinned_sources": [self.sources.view(i) for i in sorted(pinned)],
            "recent_sources": [
                self.sources.view(i) for i in list(self.sources.records)[-8:] if i not in pinned
            ],
            "source_count": len(self.sources.records),
            "source_lookup": "Use task_state with path/offset/limit to query all observed sources.",
            "pending_submission": self.pending_submission,
            "file_progress": self.file_progress()[:12],
            "phase": "repair"
            if self.pending_submission
            else (
                "wrap_up"
                if remaining_rounds is not None and remaining_rounds <= 10
                else "investigate"
            ),
            "remaining_rounds": remaining_rounds,
        }
        if self.mode == "fix":
            test = self.test
            current_test = (
                test is not None
                and self.version is not None
                and (test["workspace_version"] == self.version)
            )
            submission = self.submission
            verified = self.version is not None and self.verified_version == self.version
            state.update(
                workspace_version=self.version,
                edited_file_count=len(self.edited),
                recent_edited_files=list(self.edited)[-STATE_ITEMS:],
                current_version_test_status=(
                    test["status"] if current_test and test else "unverified"
                ),
                last_test={**test, "current_version": current_test} if test else None,
                current_version_submission_verified=bool(verified),
                last_submission=submission,
            )
        elif self.mode == "review":
            state.update(
                **self.initial,
                scope_requested=self.scope_requested,
                retrieved_diff_page_count=len(self.diff_pages),
                recent_retrieved_diff_pages=list(self.diff_pages.values())[-STATE_ITEMS:],
                issued_evidence_count=len(self.evidence),
                recent_issued_evidence=list(self.evidence.values())[-STATE_ITEMS:],
                last_submission=self.submission,
            )
        if (
            self.submission
            and self.submission["accepted"]
            and state.get("current_version_submission_verified", True)
        ):
            state["phase"] = "finalize"
        if (
            self.mode == "fix"
            and self.submission
            and self.submission.get("accepted")
            and self.submission.get("verification_status") == "environment_blocked"
        ):
            state["phase"] = "finalize_unverified"
        return state
