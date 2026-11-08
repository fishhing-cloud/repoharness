"""从真实工具观察提取有界任务状态，供下一次请求参考。"""

import json
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import ValidationError

from repoharness.contracts import ToolCall, ToolResult
from repoharness.execution.result import ExecutionResult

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
        self.verified_version: str | None = None

    def observe(self, call: ToolCall, result: ToolResult) -> None:
        """只采纳已执行工具的结构化结果，并对测试和提交保留版本关系。"""
        data = result.output if isinstance(result.output, dict) else {}
        if call.name in {"submit_fix", "submit_findings"}:
            self.submission = {
                "accepted": result.ok and data.get("accepted") is True,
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
            if call.name == "get_fix_diff" and result.ok:
                self.version = _text(data.get("workspace_version")) or self.version
            if call.name == "run_tests":
                self._observe_test(result.output)
            elif call.name == "submit_fix":
                self.verified_version = (
                    _text(data.get("workspace_version"))
                    if result.ok and data.get("accepted") is True
                    else None
                )
                if not result.ok:
                    self._observe_test(data.get("test_result"))
        elif self.mode == "review" and result.ok:
            if call.name == "get_review_diff":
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
        if "changed_files" in data:
            self.scope_requested = True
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

    def snapshot(self) -> dict[str, Any]:
        """生成小型请求数据区块，测试旧版本始终显式标记为历史。"""
        state: dict[str, Any] = {"mode": self.mode}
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
        return state
