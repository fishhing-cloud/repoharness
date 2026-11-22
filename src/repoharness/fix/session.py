"""编排修复任务的提交验证与报告；共享 Loop 只调用公共完成检查接口。"""

import hashlib
from collections.abc import Sequence
from typing import Any

from pydantic import ValidationError

from repoharness.contracts import Message, RunResult, ToolCall, ToolResult
from repoharness.execution.base import TestRunner
from repoharness.execution.config import TaskConfig
from repoharness.execution.result import ExecutionResult
from repoharness.execution.selection import TestSelection
from repoharness.fix.patch import PatchSnapshot
from repoharness.fix.report import render_report
from repoharness.fix.schemas import FixInput, SubmitFixArgs
from repoharness.fix.verification import environment_blocked
from repoharness.sessions.artifacts import atomic_write, write_json
from repoharness.tools.base import ToolError
from repoharness.tools.workspace import resolve_path
from repoharness.workspaces.copy_workspace import TaskWorkspace
from repoharness.workspaces.diffs import compare_versions, explicit_versions


class FixSession:
    """保存初始版本、真实测试和有效提交；文字声明不能替代最新补丁的验证。"""

    def __init__(
        self,
        workspace: TaskWorkspace,
        config: TaskConfig,
        runner: TestRunner | None,
        *,
        issue: FixInput,
    ) -> None:
        """复用 run_tests 的隔离执行器，基准和报告都位于模型可写工作区之外。"""
        self.workspace = workspace
        self.config = config
        self.runner = runner
        self.run_dir = workspace.run_dir
        self.snapshot = PatchSnapshot(workspace, config)
        self.submission: SubmitFixArgs | None = None
        self.verified_version: str | None = None
        self.accepted_version: str | None = None
        self.environment_blockers: list[dict[str, Any]] = []
        self.revision = 0
        self.attempts = 0
        self.status = "pending"
        # 固定文件输入，不让后续聊天或原始输入文件的变化覆盖本任务。
        self.issue = issue.model_copy(deep=True)
        write_json(self.run_dir / "fix-input.json", self.issue.model_dump(mode="json"))
        self.test_runs: list[ExecutionResult] = []
        self.verification_runs: list[ExecutionResult] = []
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
                self.workspace,
                from_version,
                to_version,
                path=path,
                offset=offset,
                max_chars=max_chars,
            )
        data = self._task_diff(path, offset, max_chars)
        data.update(
            comparison_kind="task",
            from_version=data["base_version"],
            to_version=data["workspace_version"],
            version_kind="git_tree",
            offset=offset,
        )
        return data

    def _task_diff(self, path: str | None, offset: int, max_chars: int) -> dict[str, Any]:
        """读取初始副本到当前版本的 diff，长正文分页，不能更换比较基准。"""
        patch = self.snapshot.build()
        if path is None:
            text = patch.text
        else:
            name = (
                resolve_path(self.workspace.path, path).relative_to(self.workspace.path).as_posix()
            )
            if name not in patch.diffs:
                raise ToolError(
                    "not_changed_file", "文件没有文本变更，请先不传 path 查看修改列表。"
                )
            text = patch.diffs[name]
        if offset > len(text):
            raise ToolError("invalid_diff_offset", "offset 超出 diff 长度，请按 next_offset 续读。")
        end = min(len(text), offset + max_chars)
        return {
            "base_version": patch.base_version,
            "workspace_version": patch.workspace_version,
            "changed_files": patch.files,
            "violations": patch.violations,
            "diff": text[offset:end],
            "next_offset": end if end < len(text) else None,
        }

    def submit(self, submission: SubmitFixArgs) -> dict[str, Any]:
        """在最新补丁上重跑模型选择或仓库默认的测试范围，不沿用旧结果或收集结果。"""
        self.attempts += 1
        self.submission = submission.model_copy(deep=True)
        self.verified_version = None
        self.accepted_version = None
        self.environment_blockers = []
        self.status = "verification_failed"
        try:
            patch = self.snapshot.build()
            if patch.violations:
                raise ToolError(
                    "invalid_patch", "补丁包含未获准的修改。", output={"issues": patch.violations}
                )
            if not patch.files or not patch.text:
                raise ToolError(
                    "no_changes", "没有实际补丁，不能把未修改的缺陷任务提交为修复成功。"
                )
            if not self.workspace.original_unchanged():
                raise ToolError(
                    "source_changed", "原仓库已经变化；保留补丁，但请创建新任务重新验证。"
                )
            if not self.config.tests or self.runner is None:
                raise ToolError(
                    "missing_test_configuration",
                    "未能发现可见测试入口。请补充项目环境信息，或在 "
                    "REPOHARNESS_TASK_CONFIG 中声明可信测试入口后重启任务。",
                )
            verified_entries = []
            for entry in self.config.tests:
                if self.workspace.version() != patch.workspace_version:
                    raise ToolError("stale_test_result", "补丁在验证期间变化，请重新提交。")
                result = self.runner.execute(
                    entry, selection=TestSelection(targets=submission.targets)
                )
                self.verification_runs.append(result)
                if result.workspace_version != patch.workspace_version:
                    raise ToolError(
                        "stale_test_result", "测试绑定了其他工作区版本，不能接受该结论。"
                    )
                if environment_blocked(result):
                    self.environment_blockers.append(result.model_dump(mode="json"))
                    continue  # 仅环境阻塞放宽，后续入口若出现真实测试失败仍拒绝整个提交。
                if (
                    not result.ok
                    or result.exit_code != 0
                    or result.error_type is not None
                    or result.selection is not None
                    and result.selection.collect_only
                ):
                    raise ToolError(
                        "fix_verification_failed",
                        f"测试入口 {result.entry} 未通过完成验证，请继续修复。",
                        output={
                            "message": "当前补丁未通过完成验证，请根据真实测试输出继续修复。",
                            "test_result": result.model_dump(mode="json"),
                        },
                    )
                verified_entries.append(entry)
            if self.workspace.version() != patch.workspace_version:
                raise ToolError("stale_test_result", "完成验证后补丁又发生变化，请重新提交。")
            if not self.workspace.original_unchanged():
                raise ToolError("source_changed", "验证期间原仓库发生变化，请创建新任务重新验证。")
            self.accepted_version = patch.workspace_version
            self.verified_version = None if self.environment_blockers else patch.workspace_version
            self.revision += 1
            self.status = "submitted_unverified" if self.environment_blockers else "submitted"
            return {
                "accepted": True,
                "submission_revision": self.revision,
                "workspace_version": patch.workspace_version,
                "changed_files": [item["path"] for item in patch.files],
                "verified_entries": verified_entries,
                "verification_status": "environment_blocked"
                if self.environment_blockers
                else "passed",
                "tests_passed": not bool(self.environment_blockers),
                "environment_blockers": self.environment_blockers,
                "verified_targets": list(submission.targets),
                "verification_scope": "model_selected"
                if submission.targets
                else "project_defaults",
                "patch": str(self.run_dir / "patch.diff"),
                "report": str(self.run_dir / "report.md"),
                "note": (
                    "补丁已提交，但环境准备失败，测试未验证，不能声称修复成功。"
                    if self.environment_blockers
                    else (
                        "最新补丁通过所选范围的可见测试；不代表全部回归、隐藏测试或语义正确性通过。"
                    )
                ),
            }
        except KeyboardInterrupt:
            self.status = "interrupted"
            raise
        finally:
            # 测试失败或用户中断，也保留当前补丁、说明和已取得的真实结果。
            self.save()

    def validate_completion(self, messages: Sequence[Message]) -> str | None:
        """要求最近的 submit_fix 成功且版本仍然一致，阻止提前结束或沿用旧补丁结论。"""
        accepted = self.accepted_version or self.verified_version
        if accepted is None:
            return "请先修改生产代码，再调用 submit_fix 选择公开测试重跑，并提交修复说明。"
        try:
            if self.workspace.version() != accepted:
                return "提交后补丁已经变化，旧测试结论失效；请再次调用 submit_fix。"
            if not self.workspace.original_unchanged():
                return "原仓库已经变化，不能将当前任务标记为验证完成。"
        except (ToolError, OSError):
            return "无法核对当前副本或原仓库版本，不能将任务标记为验证完成。"
        call_id = next(
            (
                call.id
                for message in reversed(messages)
                if message.role == "assistant"
                for call in reversed(message.tool_calls)
                if call.name == "submit_fix"
            ),
            None,
        )
        for message in reversed(messages):
            if call_id is not None and message.role == "tool" and message.tool_call_id == call_id:
                result = message.content
                if isinstance(result, ToolResult) and result.ok and isinstance(result.output, dict):
                    payload = result.output
                    if (
                        payload.get("accepted") is True
                        and payload.get("submission_revision") == self.revision
                        and payload.get("workspace_version") == accepted
                    ):
                        return None
                break
        return "最近一次 submit_fix 尚未成功，请修正反馈后重新提交。"

    def observe_tool(self, call: ToolCall, result: ToolResult) -> None:
        """只接收真实 run_tests 结果；同版本出现测试失败时，使已有完成验证失效。"""
        if call.name != "run_tests":
            return
        try:
            execution = ExecutionResult.model_validate(result.output)
        except ValidationError:
            return
        self.test_runs.append(execution)
        if not execution.ok and execution.workspace_version == self.accepted_version:
            self.verified_version = None
            if not environment_blocked(execution):
                self.accepted_version = None

    def save(self, result: RunResult | None = None) -> None:
        """保存补丁、结构化结果和报告；中断状态与补丁是否验证分别记录。"""
        patch = self.snapshot.build()
        source_unchanged = self.workspace.original_unchanged()
        verified = (
            self.verified_version == patch.workspace_version
            and source_unchanged
            and not patch.violations
        )
        data: dict[str, Any] = {
            "schema_version": 1,
            "task_mode": "fix",
            "run_id": self.run_dir.name,
            "status": self.status,
            "issue": self.issue.description,
            "task": self.issue.model_dump(mode="json"),
            "base_version": patch.base_version,
            "workspace_version": patch.workspace_version,
            "source_unchanged": source_unchanged,
            "summary": self.submission.summary if self.submission else "尚未收到修复提交。",
            "changes": self.submission.changes if self.submission else [],
            "unresolved_issues": self.submission.unresolved_issues if self.submission else [],
            "changed_files": patch.files,
            "violations": patch.violations,
            "patch_file": "patch.diff",
            "patch_sha256": hashlib.sha256(patch.text.encode("utf-8")).hexdigest(),
            "verification": {
                "current_patch_verified": verified,
                "accepted_version": self.accepted_version,
                "status": "environment_blocked"
                if self.environment_blockers and self.accepted_version == patch.workspace_version
                else ("passed" if verified else "unverified"),
                "environment_blockers": self.environment_blockers,
                "verified_version": self.verified_version,
                "required_entries": list(self.config.tests),
                "requested_targets": list(self.submission.targets) if self.submission else [],
                "scope": (
                    "model_selected"
                    if self.submission and self.submission.targets
                    else "project_defaults"
                ),
                "submission_attempts": self.attempts,
                "accepted_revision": self.revision,
            },
            "test_runs": [item.model_dump(mode="json") for item in self.test_runs],
            "verification_runs": [item.model_dump(mode="json") for item in self.verification_runs],
            "correctness_evaluation": "not_performed",
            "error": result.error if result else None,
        }
        if result is not None:
            data["runtime"] = {
                "status": result.status,
                "rounds": result.rounds,
                **result.tool_metrics(),
            }
        # 禁止 Windows 文本模式把补丁中的 LF/CRLF 再转换一次。
        atomic_write(self.run_dir / "patch.diff", patch.text, newline="")
        write_json(self.run_dir / "fix-result.json", data)
        atomic_write(self.run_dir / "report.md", render_report(data))

    def finish(self, result: RunResult) -> None:
        """所有停止路径保留当前 patch 和固定 Issue，后续聊天不覆盖任务定义。"""
        # 完成检查到工件保存之间如果有外部改动，运行结果也必须退回未完成状态。
        if result.status == "completed" and (
            (self.accepted_version or self.verified_version) != self.workspace.version()
            or not self.workspace.original_unchanged()
        ):
            result.status = "validation_failed"
            result.error = "补丁或原仓库在保存前发生变化，需要重新提交验证。"
        self.status = (
            "submitted_unverified"
            if result.status == "completed"
            and self.environment_blockers
            and self.verified_version is None
            else result.status
        )
        self.save(result)
