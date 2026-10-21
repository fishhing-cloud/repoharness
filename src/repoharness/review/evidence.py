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
        """验证读取范围，返回包含原始代码的证据；超限时要求缩小范围而非静默截断。"""
        self.snapshot.assert_unchanged()
        name = relative_path(path)
        raw, lines = read_text(self.snapshot.workspace(side).path, name)
        stop = min(start + 79, len(lines)) if end is None else end
        if start < 1 or stop < start or stop > len(lines) or stop - start >= 200:
            raise ToolError("invalid_evidence_range", "行范围越界或超过 200 行，请调整读取范围。")
        quote = "\n".join(lines[start - 1 : stop])
        if len(quote) > 16000:
            raise ToolError("evidence_too_large", "代码片段超过 16000 字符，请缩短行范围。")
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
