"""始终保存评测原始汇总，仅在完整且环境/评分正常时生成可读 Markdown。"""

from pathlib import Path
from typing import Any

from repoharness.evaluation.fix_reporting import render_fix_summary
from repoharness.evaluation.review_reporting import aggregate_review, render_review_summary
from repoharness.sessions.artifacts import atomic_write, write_json


def _total(rows: list[dict[str, Any]], name: str) -> int | None:
    """完整已知才计算总数；旧工件缺少统计时不补零。"""
    values: list[int | None] = [row.get(name) for row in rows]
    return (
        sum(value for value in values if value is not None)
        if all(value is not None for value in values)
        else None
    )


def _group(rows: list[dict[str, Any]], name: str) -> dict[str, int]:
    """按原始成功数与分母相加，不平均任务级百分比。"""
    return {
        "passed": sum(row.get(name, {}).get("passed", 0) for row in rows),
        "total": sum(row.get(name, {}).get("total", 0) for row in rows),
    }


def _group_text(data: dict[str, Any], name: str) -> str:
    """显示通过数/总数；未取得评分记录时明确标记不可用。"""
    group = data.get(name)
    return f"{group['passed']} / {group['total']}" if group is not None else "N/A"


def _tool_text(data: dict[str, Any]) -> str:
    """同时显示工具成功次数、调用分母和比例，避免零调用被写成零成功率。"""
    successes, calls, rate = (
        data.get("tool_success_count"),
        data.get("tool_calls"),
        data.get("tool_success_rate"),
    )
    count = "未知" if successes is None else str(successes)
    total = "未知" if calls is None else str(calls)
    percent = "N/A" if rate is None else f"{rate:.2%}"
    return f"{count} / {total}（{percent}）"


def _usage_text(data: dict[str, Any]) -> str:
    """显示已知 Token 总量及缺失覆盖情况，不把已知部分冒充完整总量。"""
    details = []
    if data.get("unknown_attempts"):
        details.append(f"{data['unknown_attempts']} 次调用用量缺失")
    if data["unknown_runs"]:
        details.append(f"{data['unknown_runs']} 次运行用量未知")
    suffix = "（已知部分；" + "；".join(details) + "）" if details else ""
    return str(data["known_total"]) + suffix


def _run_usage_text(usage: dict[str, Any], name: str) -> str:
    """逐项展示成功响应的实际用量，并明确该项是否仍有缺失调用。"""
    value = usage.get(name)
    if value is None:
        return "未知"
    missing = usage.get("missing_" + name, usage.get("unknown_attempts", 0)) or 0
    return f"{value}（已知部分；{missing} 次调用缺失）" if missing else str(value)


def render_summary(summary: dict[str, Any]) -> str:
    """按任务类型选择报告渲染器，共享统计与保存逻辑不依赖某一种任务。"""
    if summary.get("task_mode") == "review":
        return render_review_summary(summary)
    return render_fix_summary(summary)


def save_summary(
    directory: Path, operation: str, rows: list[dict[str, Any]], planned: int
) -> dict[str, Any]:
    """JSON 始终保存；未完成、环境/评分故障或校准失败时不保留 summary.md。"""
    attempted = len(rows)
    review = bool(rows) and all(row.get("task_mode") == "review" for row in rows)
    resolved = sum(row.get("resolved") is True for row in rows)
    summary: dict[str, Any] = {
        "operation": operation,
        "planned_runs": planned,
        "attempted_runs": attempted,
        "complete": attempted == planned
        and not any(row["status"] == "interrupted" for row in rows),
        "resolved_runs": resolved if operation != "calibrate" else None,
        "resolved_rate": resolved / attempted if attempted and operation != "calibrate" else None,
        "calibrated_runs": sum(row.get("calibrated") is True for row in rows),
        "environment_errors": sum(row["status"] == "environment_error" for row in rows),
        "evaluation_errors": sum(row["status"] == "evaluation_error" for row in rows),
        "runtime_status_counts": {},
        "usage": {},
        "rows": rows,
        "model_rounds": _total(rows, "model_rounds"),
        "tool_calls": _total(rows, "tool_calls"),
        "tool_success_count": _total(rows, "tool_success_count"),
    }
    calls, successes = summary["tool_calls"], summary["tool_success_count"]
    if any("reliability" in row for row in rows):
        summary["reliability"] = {
            name: _total([row.get("reliability", {}) for row in rows], name)
            for name in (
                "api_attempts",
                "model_retries",
                "incomplete_responses",
                "incomplete_recoveries",
                "unknown_usage_attempts",
            )
        }
    context_rows = [row.get("context_metrics") for row in rows]
    if any(value is not None for value in context_rows):
        known_context = [value for value in context_rows if isinstance(value, dict)]
        summary["context_metrics"] = {
            name: sum(value.get(name, 0) for value in known_context)
            for name in ("requests_prepared", "persisted_results", "previewed_results",
                         "reread_calls", "budget_exceeded", "history_compacted_results",
                         "history_archive_skips")
        }
        summary["context_metrics"].update(
            reported_runs=len(known_context), unknown_runs=len(rows) - len(known_context),
            peak_estimated_input_tokens=max(
                (value.get("peak_estimated_input_tokens", 0) for value in known_context), default=0
            ),
        )
    if review:
        summary.update(
            task_mode="review",
            resolved_runs=None,
            resolved_rate=None,
            review_metrics=aggregate_review(rows),
        )
    summary["tool_success_rate"] = successes / calls if calls and successes is not None else None
    for row in rows:
        if status := row.get("runtime_status"):
            counts = summary["runtime_status_counts"]
            counts[status] = counts.get(status, 0) + 1
    for name in ("input_tokens", "output_tokens"):
        values = [row.get("usage", {}).get(name) for row in rows]
        known = [value for value in values if value is not None]
        missing = [
            row.get("usage", {}).get(
                "missing_" + name, row.get("usage", {}).get("unknown_attempts", 0)
            ) or 0
            for row in rows
        ]
        summary["usage"][name] = {
            "known_total": sum(
                row.get("usage", {}).get("known_" + name)
                if row.get("usage", {}).get("known_" + name) is not None
                else row.get("usage", {}).get(name) or 0
                for row in rows
            ),
            "reported_runs": len(known),
            "partial_runs": sum(
                value is not None and count > 0 for value, count in zip(values, missing)
            ),
            "unknown_runs": attempted - len(known),
            "unknown_attempts": sum(missing),
        }
    for group in ("FAIL_TO_PASS", "PASS_TO_PASS"):
        summary[group] = None if review else _group(rows, group)
    if operation == "calibrate":
        summary["calibration_metrics"] = {
            side: {
                group: _group([row.get(side, {}) for row in rows], group)
                for group in ("FAIL_TO_PASS", "PASS_TO_PASS")
            }
            for side in ("unfixed", "reference")
        }
    expected = (
        {"calibrated"}
        if operation == "calibrate"
        else {"reviewed"}
        if review
        else {"resolved", "unresolved"}
    )
    summary["report_ready"] = (
        summary["complete"]
        and attempted > 0
        and not summary["environment_errors"]
        and not summary["evaluation_errors"]
        and all(row["status"] in expected for row in rows)
        and (operation != "calibrate" or summary["calibrated_runs"] == attempted)
    )
    report = directory / "summary.md"
    if not summary["report_ready"]:
        # 清除同目录旧的成功摘要，避免后续故障或中断仍展示过期文件。
        report.unlink(missing_ok=True)
    write_json(directory / "summary.json", summary)
    if summary["report_ready"]:
        atomic_write(report, render_summary(summary))
    return summary


def reliability_lines(summary: dict[str, Any]) -> list[str]:
    """两种报告共用恢复开销展示；旧汇总没有请求记录时不反推或补零。"""
    metrics = summary.get("reliability")
    if not metrics:
        return []
    return (
        ["", "## 请求可靠性", ""]
        + [f"- {name}：{value if value is not None else '未知'}" for name, value in metrics.items()]
        + ["", "重试和截断恢复均计入模型轮数；未知 usage 不作为零费用。", ""]
    )


def context_lines(summary: dict[str, Any]) -> list[str]:
    """展示上下文整理统计，估算输入峰值不混入实际 usage 或费用。"""
    metrics = summary.get("context_metrics")
    if not metrics:
        return []
    return (["", "## 工具输出与上下文预算", ""]
            + [f"- {name}：{value}" for name, value in metrics.items()]
            + ["", "peak_estimated_input_tokens 是预算估算；实际 Token 仍以 usage 为准。", ""])
