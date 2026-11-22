"""独立 Review 评分：检查真实代码引用，按根因一对一匹配并保存可复核指标。"""

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

from repoharness.evaluation.config import ReviewEvaluationConfig
from repoharness.evaluation.review_matching import (
    ReviewJudgment,
    fingerprint,
    model_judgment,
    validate_judgment,
)
from repoharness.filesystem import filesystem_path
from repoharness.review.evidence import EvidenceStore
from repoharness.review.schemas import CodeEvidence, SubmitFindingsArgs
from repoharness.review.snapshot import ReviewSnapshot, read_text, relative_path
from repoharness.review.validation import validate_findings
from repoharness.sessions.artifacts import atomic_write, write_json
from repoharness.settings import ModelSettings
from repoharness.tasks.runner import RunArtifact
from repoharness.tools.base import ToolError


def read_json(path: Path, maximum: int = 4 * 1024 * 1024) -> Any:
    """有界读取普通 JSON；拒绝软链接，避免评分器读取数据目录外的意外内容。"""
    if path.is_symlink():
        raise ValueError("评分文件不能是符号链接")
    with filesystem_path(path).open("rb") as stream:
        raw = stream.read(maximum + 1)
    if len(raw) > maximum:
        raise ValueError("评分文件超过大小限制：" + path.name)
    return json.loads(raw.decode("utf-8-sig"))


def load_references(private: Path, snapshot: ReviewSnapshot) -> dict[str, Any]:
    """保留原始标注，只纳入变更文件且标为 PR 引入的 TP；根因位置不强行改成 diff 行。"""
    original = read_json(private / "golden-comments.json")
    records = original["findings"]
    pr = original["pr"]
    if (
        pr["base"] != snapshot.specification.base_label
        or pr["head"] != snapshot.specification.head_label
    ):
        raise ValueError("原始标注的 base/head 与公开任务不一致")
    groups_path = private / "reference-groups.json"
    declared = read_json(groups_path) if groups_path.is_file() else []
    groups: list[list[int]] = []
    assigned: set[int] = set()
    for group in declared:
        indices = group["source_indices"]
        if (
            not group.get("reason")
            or len(indices) < 2
            or len(indices) != len(set(indices))
            or any(
                type(i) is not int
                or i < 0
                or i >= len(records)
                or records[i]["tp_fp"] != "tp"
                or i in assigned
                for i in indices
            )
        ):
            raise ValueError("参考根因分组无效或重复使用原始标注")
        assigned.update(indices)
        groups.append(indices)
    for index, item in enumerate(records):
        if item["tp_fp"] not in {"tp", "fp"}:
            raise ValueError("未知原始 TP/FP 标签")
        if item["tp_fp"] == "tp" and index not in assigned:
            groups.append([index])
    references = []
    excluded = []
    for indices in sorted(groups, key=min):
        aliases = []
        for index in indices:
            item = records[index]
            name = relative_path(item["file"])
            start, stop = item["start_line"], item["end_line"]
            if type(start) is not int or type(stop) is not int or not 1 <= start <= stop:
                raise ValueError("原始参考行范围无效")
            change = snapshot.changes.get(name)
            if item.get("scope", "introduced-by-pr") != "introduced-by-pr":
                excluded.append({"source_index": index, "reason": "not_introduced_by_pr"})
                continue
            if not change or not change.head_lines:
                excluded.append({"source_index": index, "reason": "no_head_change_in_file"})
                continue
            changed = sorted(
                line for line in (change.head_lines if change else ()) if start <= line <= stop
            )
            _, lines = read_text(snapshot.head.path, name)
            if stop > len(lines):
                raise ValueError("参考标注行号超出固定 head 文件")
            if item["severity"] not in {"critical", "high", "medium", "low"}:
                raise ValueError("未知参考严重级别")
            aliases.append(
                {
                    "source_index": index,
                    "path": name,
                    "start_line": start,
                    "end_line": stop,
                    "anchor_line": changed[0]
                    if changed
                    else min(change.head_lines, key=lambda line: abs(line - start)),
                    "anchor_basis": "direct_changed_line" if changed else "changed_file_context",
                    "message": item["message"],
                    "severity": item["severity"],
                    "category": item["category"],
                    "difficulty": item.get("difficulty"),
                    "code": "\n".join(lines[max(0, start - 8) : min(stop + 7, start + 40)]),
                }
            )
        if aliases:
            references.append({"id": f"g{min(indices):03d}", "aliases": aliases})
    return {
        "references": references,
        "source_tp": sum(item["tp_fp"] == "tp" for item in records),
        "source_fp": sum(item["tp_fp"] == "fp" for item in records),
        "excluded": excluded,
        "duplicate_groups": declared,
        "scope": "PR-introduced TP roots in head-changed files; original locations preserved",
    }


def candidates_from_artifact(
    artifact: RunArtifact, snapshot: ReviewSnapshot
) -> tuple[list[dict[str, Any]], bool]:
    """重新核对保存的证据原文和版本；引用无效只令该 finding 不得分，不伪造正确性。"""
    data = read_json(artifact.run_dir / "findings.json")
    specification = snapshot.specification
    task = data["task"]
    if (
        task["base"]["version"] != snapshot.base_version
        or task["head"]["version"] != snapshot.head_version
        or task["base"]["label"] != specification.base_label
        or task["head"]["label"] != specification.head_label
        or task["title"] != specification.title
        or task["description"] != specification.description
        or task.get("source_url") != specification.source_url
    ):
        raise ValueError("Review 工件与固定 PR、base/head 内容版本不一致")
    submission = SubmitFindingsArgs.model_validate(
        {
            "summary": data["summary"],
            "findings": data["findings"],
            "limitations": [],
        }
    )
    evidence = EvidenceStore(snapshot)
    for raw in data["evidence"]:
        try:
            record = CodeEvidence.model_validate(raw)
            actual = evidence.read(record.side, record.path, record.start_line, record.end_line)
            if actual != record:
                # 实际签发的 ID 也不能使一条被篡改的记录意外通过。
                evidence.records.pop(actual.id, None)
        except (ValueError, OSError, ToolError):
            continue
    candidates = []
    for index, finding in enumerate(submission.findings):
        error = None
        try:
            validate_findings(
                SubmitFindingsArgs(summary="Independent citation check", findings=[finding]),
                snapshot,
                evidence,
                set(data["diff_paths_read"]),
            )
        except (ValueError, OSError, ToolError) as caught:
            error = str(caught)
        candidates.append(
            {
                "candidate_id": index,
                **finding.model_dump(mode="json"),
                "citation_valid": error is None,
                "citation_error": error,
                "evidence": [
                    evidence.records[key].model_dump(mode="json")
                    for key in finding.evidence_ids
                    if key in evidence.records
                ],
            }
        )
    submitted = data.get("submission_revision", 0) > 0
    return candidates, submitted


def review_metrics(payload: dict[str, Any], judgment: ReviewJudgment) -> dict[str, Any]:
    """按根因一对一计算固定参考集指标；重复与无效引用保留在候选分母。"""
    candidates, references = payload["candidates"], payload["references"]
    matched = [item for item in judgment.decisions if item.reference_id is not None]
    true_positive = len(matched)
    false_positive = len(candidates) - true_positive
    false_negative = len(references) - true_positive
    precision = true_positive / len(candidates) if candidates else None
    recall = true_positive / len(references) if references else None
    denom = 2 * true_positive + false_positive + false_negative
    reference_map = {item["id"]: item for item in references}
    severity_correct = sum(
        candidates[item.candidate_id]["severity"]
        in {alias["severity"] for alias in reference_map[item.reference_id]["aliases"]}
        for item in matched
    )
    metrics: dict[str, Any] = {
        "tp": true_positive,
        "fp": false_positive,
        "fn": false_negative,
        "precision": precision,
        "recall": recall,
        "f1": 2 * true_positive / denom if denom else None,
        "candidate_count": len(candidates),
        "reference_count": len(references),
        "duplicate_count": sum(item.duplicate_of is not None for item in judgment.decisions),
        "invalid_citation_count": sum(not item["citation_valid"] for item in candidates),
        "severity_correct": severity_correct,
        "severity_total": len(matched),
        "clean_task_count": int(not references),
        "clean_task_with_findings": int(not references and bool(candidates)),
    }
    metrics.update(
        duplicate_rate=metrics["duplicate_count"] / len(candidates) if candidates else None,
        invalid_citation_rate=metrics["invalid_citation_count"] / len(candidates)
        if candidates
        else None,
        severity_accuracy=severity_correct / len(matched) if matched else None,
    )
    return metrics


def environment_failure(artifact: RunArtifact) -> str | None:
    """按需测试的环境故障也要保留；普通断言失败或未收集到所选测试不冒充环境故障。"""
    path = artifact.run_dir / "environment.json"
    if filesystem_path(path).is_file():
        state = read_json(path)
        if state.get("status") in {"failed", "interrupted", "preparing"}:
            return str(state.get("error_type") or "environment_preparation_failed")
    data = read_json(artifact.run_dir / "findings.json")
    infrastructure = {
        "runtime_environment_failed",
        "execution_environment_error",
        "container_start_failed",
        "container_cleanup_failed",
        "missing_test_report",
        "invalid_test_report",
        "test_oom",
    }
    for run in data.get("test_runs", []):
        error = run.get("error_type") or ""
        if error in infrastructure or error.startswith(("docker_", "environment_", "image_")):
            return str(error)
    return None


class ReviewEvaluator:
    """只在独立目录读取标签和评分，不修改日常 Review 状态或回传隐藏信息。"""

    def __init__(
        self, config: ReviewEvaluationConfig, connection: ModelSettings | None = None
    ) -> None:
        """评分连接独立于工作 ModelClient，人工模式不需要凭据。"""
        self.config = config
        self.connection = connection

    def evaluate(
        self,
        artifact: RunArtifact,
        snapshot: ReviewSnapshot,
        labels: dict[str, Any],
        output: Path,
    ) -> dict[str, Any]:
        """生成判定请求；没有人工决定则 pending，绝不把未评分当成零分。"""
        output.mkdir(parents=True, exist_ok=True)
        candidates, submitted = candidates_from_artifact(artifact, snapshot)
        payload = {
            "base_version": snapshot.base_version,
            "head_version": snapshot.head_version,
            "candidates": candidates,
            "references": labels["references"],
        }
        digest = fingerprint(payload)
        request = {"input_sha256": digest, **payload}
        write_json(output / "judgment-request.json", request)
        write_json(output / "reference-audit.json", labels)
        record: dict[str, Any] = {
            "task_mode": "review",
            "resolved": None,
            "runtime": {
                "status": artifact.result.status,
                "model_rounds": artifact.result.rounds,
                **artifact.result.tool_metrics(),
            },
            "submitted": submitted,
            "scoring_scope": "fixed_reference_root_match",
            "note": "参考标签和语义匹配均可能有误；未匹配不充分证明该候选是假问题。",
        }
        record["runtime"]["usage"] = {}
        for name in ("input_tokens", "output_tokens"):
            values = [getattr(item, name) for item in artifact.result.usages]
            record["runtime"]["usage"][name] = (
                sum(item for item in values if item is not None)
                if values and all(item is not None for item in values)
                else None
            )
        if fault := environment_failure(artifact):
            record.update(status="environment_error", error_type=fault)
            write_json(output / "evaluation.json", record)
            return record
        if not candidates:
            judgment = ReviewJudgment(input_sha256=digest, decisions=[])
            judge: dict[str, Any] = {"method": "empty_candidate_set", "calls": 0}
        elif self.config.matching == "manual":
            decision_path = (
                self.config.decisions_dir / (artifact.run_dir.name + ".json")
                if self.config.decisions_dir
                else None
            )
            if decision_path is None or not decision_path.is_file():
                record.update(
                    status="awaiting_adjudication",
                    judgment_request=str(output / "judgment-request.json"),
                    decision_filename=artifact.run_dir.name + ".json",
                )
                write_json(
                    output / "judgment-template.json",
                    {
                        "input_sha256": digest,
                        "decisions": [
                            {
                                "candidate_id": index,
                                "reference_id": None,
                                "duplicate_of": None,
                                "reason": "TODO: 人工复核根因后填写，不能直接提交此模板。",
                                "confidence": "low",
                            }
                            for index in range(len(candidates))
                        ],
                    },
                )
                write_json(output / "evaluation.json", record)
                return record
            judgment = validate_judgment(
                ReviewJudgment.model_validate(read_json(decision_path)), payload
            )
            if any(item.reason.startswith("TODO:") for item in judgment.decisions):
                raise ValueError("请实际完成复核，不能把未填写的模板作为评分决定")
            judge = {"method": "manual_reference_match", "calls": 0}
        else:
            if self.connection is None:
                raise ValueError("Review LLM 评分需要显式的模型连接")
            connection = replace(
                self.connection,
                model=self.config.judge_model or self.connection.model,
                max_output_tokens=(
                    self.config.max_judge_output_tokens or self.connection.max_output_tokens
                ),
            )
            judgment, judge = model_judgment(
                payload, connection, output, self.config.max_judge_attempts
            )
        validate_judgment(judgment, payload)
        metrics = review_metrics(payload, judgment)
        record.update(status="reviewed", review_metrics=metrics, judge=judge)
        write_json(output / "judgment.json", judgment.model_dump(mode="json"))
        write_json(output / "evaluation.json", record)
        atomic_write(
            output / "evaluation.md",
            "# 独立 Review 评分\n\n"
            + f"方法：{judge['method']}；固定参考根因 TP/FP/FN："
            + f"{metrics['tp']}/{metrics['fp']}/{metrics['fn']}。\n\n"
            + "未匹配可能是遗漏参考标签，也可能是误报，需查看 judgment.json 的逐条解释。\n",
        )
        return record
