"""只对实际读取过的固定版本代码签发证据 ID，不接受模型自己编造的引用。"""

import hashlib
import json

from repoharness.review.schemas import CodeEvidence, ReviewSide
from repoharness.review.snapshot import ReviewSnapshot, read_text, relative_path
from repoharness.tools.base import ToolError


class EvidenceStore:
    """在内存保存证据，原始文件仍在固定副本中；报告持久化全部签发内容。"""

    def __init__(self, snapshot: ReviewSnapshot) -> None:
        """绑定唯一审查任务，证据不能跨任务或跨版本复用。"""
        self.snapshot = snapshot
        self.records: dict[str, CodeEvidence] = {}

    def read(self, side: ReviewSide, path: str, start: int, end: int | None) -> CodeEvidence:
        """按实际 EOF 约束终点；无效起点或超限返回明确边界，证据只绑定实际读到的行。"""
        self.snapshot.assert_unchanged()
        name = relative_path(path)
        raw, lines = read_text(self.snapshot.workspace(side).path, name)
        stop = min(start + 79 if end is None else end, len(lines))
        if start < 1 or stop < start or stop - start >= 200:
            message = "读取起点越界、范围倒置或实际范围超过 200 行，请按返回边界分段读取。"
            raise ToolError(
                "invalid_evidence_range",
                message,
                output={
                    "message": message,
                    "path": name,
                    "side": side,
                    "total_lines": len(lines),
                    "max_lines": 200,
                    "requested_range": {"start_line": start, "end_line": end},
                    "suggested_range": {
                        "start_line": start if 1 <= start <= len(lines) else 1,
                        "end_line": min(start + 199, len(lines))
                        if 1 <= start <= len(lines)
                        else min(80, len(lines)),
                    }
                    if lines
                    else None,
                },
            )
        quote = "\n".join(lines[start - 1 : stop])
        if len(quote) > 16000:
            raise ToolError(
                "evidence_too_large",
                "代码片段超过 16000 字符，请缩短行范围。",
                output={
                    "message": "代码片段超过 16000 字符，请缩短行范围。",
                    "path": name,
                    "side": side,
                    "total_lines": len(lines),
                    "actual_chars": len(quote),
                    "max_chars": 16000,
                },
            )
        payload = {
            "side": side,
            "path": name,
            "start_line": start,
            "end_line": stop,
            "file_sha256": hashlib.sha256(raw).hexdigest(),
            "snapshot_version": self.snapshot.version(side),
            "quote": quote,
        }
        digest = hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()[:32]
        evidence = CodeEvidence.model_validate({"id": "ev_" + digest, **payload})
        self.records[evidence.id] = evidence
        return evidence
