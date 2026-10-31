"""确定性检查 finding 的定位、版本、证据与明显重复，不判断问题的语义正确性。"""

import re

from repoharness.review.evidence import EvidenceStore
from repoharness.review.schemas import SubmitFindingsArgs
from repoharness.review.snapshot import ReviewSnapshot, relative_path
from repoharness.tools.base import ToolError


def validate_findings(
    submission: SubmitFindingsArgs,
    snapshot: ReviewSnapshot,
    evidence: EvidenceStore,
    diff_paths_read: set[str],
) -> None:
    """全部候选通过才允许提交；引用合法不等于问题成立，语义正确性留给独立评测。"""
    snapshot.assert_unchanged()
    seen: list[tuple[str, str, str, int, int]] = []
    for index, finding in enumerate(submission.findings, 1):
        name = relative_path(finding.path)
        finding.path = name
        change = snapshot.changes.get(name)
        if change is None:
            raise ToolError("finding_outside_diff", f"第 {index} 项没有对应的变更文件。")
        changed = change.base_lines if finding.side == "base" else change.head_lines
        if not any(finding.start_line <= line <= finding.end_line for line in changed):
            raise ToolError("finding_outside_diff", f"第 {index} 项定位未覆盖该侧的实际变更行。")
        if name not in diff_paths_read:
            raise ToolError(
                "diff_not_read",
                f"请先读取 {name} 的固定 diff，再提交 finding。",
                output={
                    "message": "该候选所在文件的固定 diff 尚未读取，请补读后保留候选重新提交。",
                    "finding_index": index,
                    "path": name,
                    "next_tool": "get_review_diff",
                    "arguments": {"path": name},
                },
            )
        references = []
        for identifier in finding.evidence_ids:
            record = evidence.records.get(identifier)
            if record is None:
                raise ToolError(
                    "unknown_evidence",
                    f"第 {index} 项引用了未签发的证据。",
                    output={
                        "message": "请使用实际签发的证据ID；尚未读取时调用 read_review_file。",
                        "finding_index": index,
                        "path": name,
                        "side": finding.side,
                        "available_evidence": [
                            {
                                "id": item.id,
                                "start_line": item.start_line,
                                "end_line": item.end_line,
                            }
                            for item in evidence.records.values()
                            if item.path == name and item.side == finding.side
                        ][-8:],
                    },
                )
            if record.snapshot_version != snapshot.version(record.side):
                raise ToolError("stale_evidence", "证据版本与审查版本不一致，请重新读取。")
            references.append(record)
        if not any(
            record.path == name
            and record.side == finding.side
            and record.start_line <= finding.start_line
            and record.end_line >= finding.end_line
            for record in references
        ):
            raise ToolError(
                "evidence_location_mismatch",
                f"第 {index} 项缺少覆盖定位的同侧代码证据。",
                output={
                    "message": "引用范围未覆盖问题位置；请补读该位置并使用返回的证据ID。",
                    "finding_index": index,
                    "path": name,
                    "side": finding.side,
                    "required_range": {
                        "start_line": finding.start_line,
                        "end_line": finding.end_line,
                    },
                    "provided_evidence": [
                        {
                            "id": item.id,
                            "path": item.path,
                            "side": item.side,
                            "start_line": item.start_line,
                            "end_line": item.end_line,
                        }
                        for item in references
                    ],
                },
            )
        title = re.sub(r"\W+", "", finding.title.casefold())
        for old_path, old_side, old_title, start, stop in seen:
            if (
                name == old_path
                and finding.side == old_side
                and title == old_title
                and max(start, finding.start_line) <= min(stop, finding.end_line)
            ):
                raise ToolError(
                    "duplicate_finding", f"第 {index} 项与前面的同定位、同标题问题重复。"
                )
        seen.append((name, finding.side, title, finding.start_line, finding.end_line))
