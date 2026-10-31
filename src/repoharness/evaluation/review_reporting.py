"""汇总 Review 专用根因指标；不把 F2P/P2P 或修复成功率套到审查任务。"""

from typing import Any


def aggregate_review(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """先合并 TP/FP/FN 等原始计数，再计算 micro 指标，未评分行仍留在任务总分母。"""
    scored = [row["review_metrics"] for row in rows if "review_metrics" in row]
    totals: dict[str, Any] = {
        name: sum(item[name] for item in scored)
        for name in (
            "tp",
            "fp",
            "fn",
            "candidate_count",
            "reference_count",
            "duplicate_count",
            "invalid_citation_count",
            "severity_correct",
            "severity_total",
            "clean_task_count",
            "clean_task_with_findings",
        )
    }
    tp, fp, fn = totals["tp"], totals["fp"], totals["fn"]
    totals.update(
        scored_runs=len(scored),
        unscored_runs=len(rows) - len(scored),
        precision=tp / (tp + fp) if tp + fp else None,
        recall=tp / (tp + fn) if tp + fn else None,
        f1=2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None,
        duplicate_rate=totals["duplicate_count"] / totals["candidate_count"]
        if totals["candidate_count"]
        else None,
        invalid_citation_rate=totals["invalid_citation_count"] / totals["candidate_count"]
        if totals["candidate_count"]
        else None,
        severity_accuracy=totals["severity_correct"] / totals["severity_total"]
        if totals["severity_total"]
        else None,
        clean_task_false_positive_rate=(
            totals["clean_task_with_findings"] / totals["clean_task_count"]
            if totals["clean_task_count"]
            else None
        ),
    )
    return totals


def percentage(value: float | None) -> str:
    """没有相应分母时显示 N/A，不用 0% 掩盖缺失数据。"""
    return "N/A" if value is None else f"{value:.2%}"


def render_review_summary(summary: dict[str, Any]) -> str:
    """生成 Review 清洁评测报告，保留公共预算指标及模型代理评分的边界说明。"""
    from repoharness.evaluation.reporting import _tool_text, _usage_text

    calibration = summary["operation"] == "calibrate"
    metrics = summary["review_metrics"]
    lines = [
        "# RepoHarness Review 独立评测",
        "",
        f"操作：{summary['operation']}；完成：{summary['attempted_runs']}/{summary['planned_runs']}。",
        "环境策略与评分流程无故障。lazy 只静态发现环境，run_tests 时才构建隔离镜像。",
        "",
        "FAIL_TO_PASS / PASS_TO_PASS / resolved_rate：N/A（它们用于 Fix，不用于 Review）。",
        f"- model_rounds：{summary['model_rounds']}",
        f"- tool_calls：{summary['tool_calls']}",
        f"- 工具调用成功率 tool_success_rate：{_tool_text(summary)}",
        f"- usage.input_tokens：{_usage_text(summary['usage']['input_tokens'])}",
        f"- usage.output_tokens：{_usage_text(summary['usage']['output_tokens'])}",
        "",
    ]
    if calibration:
        lines += [
            f"校准通过：{summary['calibrated_runs']}/{summary['attempted_runs']}。",
            "只验证固定快照、标签协议、分组与可提交位置；不调用模型，不算 Agent 成绩。",
            "",
            "|任务|参考根因|原始 TP / FP|范围排除数|环境策略|",
            "|---|---:|---:|---:|---|",
        ]
        for row in summary["rows"]:
            lines.append(
                f"|{row['task_id']}|{row.get('reference_count')}|"
                f"{row.get('source_tp')} / {row.get('source_fp')}|{row.get('excluded_count')}|"
                f"{row.get('environment_policy')}|"
            )
    else:
        lines += [
            f"- 已评分：{metrics['scored_runs']}；未评分：{metrics['unscored_runs']}",
            f"- TP / FP / FN：{metrics['tp']} / {metrics['fp']} / {metrics['fn']}",
        ]
        for name in (
            "precision",
            "recall",
            "f1",
            "duplicate_rate",
            "invalid_citation_rate",
            "severity_accuracy",
            "clean_task_false_positive_rate",
        ):
            lines.append(f"- {name}：{percentage(metrics[name])}")
        lines += [
            "",
            "|任务|TP / FP / FN|Precision|Recall|F1|评分方式|",
            "|---|---:|---:|---:|---:|---|",
        ]
        for row in summary["rows"]:
            item = row["review_metrics"]
            lines.append(
                f"|{row['task_id']}|{item['tp']} / {item['fp']} / {item['fn']}|"
                f"{percentage(item['precision'])}|{percentage(item['recall'])}|"
                f"{percentage(item['f1'])}|{row['judge']['method']}|"
            )
    lines += [
        "",
        "## 公共运行指标",
        "",
        "|任务|重复|运行状态|模型轮数|工具数|工具成功/总数（比例）|输入 / 输出 Token|",
        "|---|---:|---|---:|---:|---|---|",
    ]
    for row in summary["rows"]:
        usage = row.get("usage", {})
        inputs, outputs = usage.get("input_tokens"), usage.get("output_tokens")
        lines.append(
            f"|{row['task_id']}|{row['repeat']}|{row.get('runtime_status', 'N/A')}|"
            f"{row.get('model_rounds', '未知')}|{row.get('tool_calls', '未知')}|{_tool_text(row)}|"
            f"{inputs if inputs is not None else '未知'} / "
            f"{outputs if outputs is not None else '未知'}|"
        )
    judge_calls = sum(row.get("judge", {}).get("calls", 0) for row in summary["rows"])
    lines += [
        "",
        "## 耗时",
        "",
        "|任务|重复|环境准备秒|Agent 秒|总耗时秒|",
        "|---|---:|---:|---:|---:|",
    ]
    for row in summary["rows"]:
        lines.append(
            f"|{row['task_id']}|{row['repeat']}|{row.get('environment_seconds', 'N/A')}|"
            f"{row.get('agent_seconds', 'N/A')}|{row.get('total_seconds', 'N/A')}|"
        )
    lines += [
        "",
        f"独立评分模型调用数：{judge_calls}；judge usage 见各项 judge 字段，不混入 Agent usage。",
        "",
        "Precision/Recall/F1 是固定参考根因匹配指标。FP 包含重复及未匹配候选，"
        "未匹配不充分证明候选错误；llm_proxy 需要抽样人工复核。",
        "本地子集与评分实现均非 ReviewBench 官方排行榜成绩。没有无缺陷任务时误报率为 N/A。",
        "重复候选不重复获得 TP，并留在候选分母；严重级别按匹配根因的原始标签比较。",
        "",
    ]
    from repoharness.evaluation.reporting import reliability_lines

    lines.extend(reliability_lines(summary))
    return "\n".join(lines)
