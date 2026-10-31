"""核验 R1 工具边界反馈；权限和引用真实性仍由原有 Hook/验证器保证。"""

from copy import deepcopy

import pytest
from repoharness.review.evidence import EvidenceStore
from repoharness.tools.base import ToolError
from tests.test_review import candidate, invoke, submit
from tests.test_review import registry as registry
from tests.test_review import review as review


def test_end_past_eof_returns_actual_range_and_stable_evidence(review, registry):
    """合法起点超过 EOF 的终点按实际范围签发，不伪造请求中的不存在行。"""
    bounded = invoke(registry, "read_review_file", path="checkout.py", start_line=1)
    clamped = invoke(registry, "read_review_file", path="checkout.py", start_line=1, end_line=999)
    assert clamped.ok and clamped.output["range_clamped"]
    assert clamped.output["end_line"] == clamped.output["total_lines"] == 5
    assert clamped.output["next_start_line"] is None
    assert clamped.output["id"] == bounded.output["id"]
    record = review.evidence.records[clamped.output["id"]]
    assert record.end_line == 5


def test_invalid_start_reports_file_length_and_suggested_range(registry):
    """起点越界继续报错，但模型获得真实 EOF 和可直接修正的范围。"""
    result = invoke(registry, "read_review_file", path="checkout.py", start_line=900)
    assert not result.ok and result.error_type == "invalid_evidence_range"
    assert result.output["total_lines"] == 5
    assert result.output["suggested_range"] == {"start_line": 1, "end_line": 5}


def test_actual_range_over_200_lines_is_still_rejected(review, monkeypatch):
    """EOF 容错不会放宽200行限制；仅替代读取数据以触发真实边界检查。"""
    monkeypatch.setattr(
        "repoharness.review.evidence.read_text", lambda root, name: (b"x\n" * 300, ["x"] * 300)
    )
    with pytest.raises(ToolError) as raised:
        EvidenceStore(review.snapshot).read("head", "checkout.py", 1, 260)
    assert raised.value.error_type == "invalid_evidence_range"
    assert raised.value.output["suggested_range"] == {"start_line": 1, "end_line": 200}


def test_submission_missing_fields_returns_targeted_rules(registry):
    """缺字段反馈指向具体候选和必须字段，不替模型补写含义或放弃校验。"""
    payload = candidate(registry)
    del payload["findings"][0]["title"]
    result = submit(registry, payload)
    assert not result.ok and result.error_type == "invalid_arguments"
    assert result.output["issues"][0]["field"] == "findings.0.title"
    assert "title" in result.output["required_finding_fields"]
    assert "1–20" in result.output["location_rule"]


def test_mismatched_evidence_feedback_has_exact_required_range(registry):
    """错侧证据依然拒绝，返回需要补读的侧别和范围，不自动认可其他证据。"""
    payload = candidate(registry)
    base = invoke(registry, "read_review_file", path="checkout.py", side="base")
    payload["findings"][0]["evidence_ids"] = [base.output["id"]]
    result = submit(registry, payload)
    assert not result.ok and result.error_type == "evidence_location_mismatch"
    assert result.output["side"] == "head" and result.output["required_range"]["start_line"] == 5


def test_unknown_evidence_lists_only_previously_issued_file_evidence(registry):
    """未知 ID 被拒绝；候选修正只能使用已读且同文件同侧的证据。"""
    payload = candidate(registry)
    expected = deepcopy(payload["findings"][0]["evidence_ids"])
    payload["findings"][0]["evidence_ids"] = ["made-up"]
    result = submit(registry, payload)
    assert not result.ok and result.error_type == "unknown_evidence"
    assert [item["id"] for item in result.output["available_evidence"]] == expected
