"""渲染 Fix 专用 F2P/P2P 与修复成功率报告，公共指标沿用共享统计。"""

from typing import Any


def render_fix_summary(summary: dict[str, Any]) -> str:
    """用结果、资源与耗时三张窄表展示完整指标，参考校准与 Agent 成绩分开解释。"""
    from repoharness.evaluation.reporting import (
        _group_text,
        _run_usage_text,
        _tool_text,
        _usage_text,
    )

    calibration = summary["operation"] == "calibrate"
    scored = summary["calibration_metrics"]["reference"] if calibration else summary
    suffix = "（参考修复校准）" if calibration else ""
    rate = summary["resolved_rate"]
    resolved_rate = "N/A（校准不计 Agent 成功率）" if calibration else f"{rate:.2%}"
    lines = [
        "# RepoHarness 独立评测",
        "",
        f"操作：{summary['operation']}；已完成：{summary['attempted_runs']}/{summary['planned_runs']}。",
        "环境准备与评分流程正常。任务未修好仍计入成功率分母。",
        "",
        f"- FAIL_TO_PASS.passed / total{suffix}：{_group_text(scored, 'FAIL_TO_PASS')}",
        f"- PASS_TO_PASS.passed / total{suffix}：{_group_text(scored, 'PASS_TO_PASS')}",
        f"- resolved_rate：{resolved_rate}；"
        f"任务通过：{summary['resolved_runs']} / {summary['attempted_runs']}"
        if not calibration
        else f"- resolved_rate：{resolved_rate}",
        f"- model_rounds：{summary['model_rounds']}",
        f"- tool_calls：{summary['tool_calls']}",
        f"- 工具调用成功率 tool_success_rate：{_tool_text(summary)}",
        f"- usage.input_tokens：{_usage_text(summary['usage']['input_tokens'])}",
        f"- usage.output_tokens：{_usage_text(summary['usage']['output_tokens'])}",
        "",
    ]
    if calibration:
        unfixed = summary["calibration_metrics"]["unfixed"]
        lines += [
            f"校准通过：{summary['calibrated_runs']}/{summary['attempted_runs']}。"
            "参考修复不属于 Agent 解题。",
            f"未修复版本 F2P：{_group_text(unfixed, 'FAIL_TO_PASS')}；"
            f"P2P：{_group_text(unfixed, 'PASS_TO_PASS')}。",
            "",
        ]
    lines += [
        "## 逐项结果",
        "",
        "|任务|重复|评分状态|运行状态|F2P|P2P|",
        "|---|---:|---|---|---:|---:|",
    ]
    for row in summary["rows"]:
        outcome = row.get("reference", {}) if calibration else row
        lines.append(
            f"|{row['task_id']}|{row['repeat']}|{row['status']}|{row.get('runtime_status', 'N/A')}|"
            f"{_group_text(outcome, 'FAIL_TO_PASS')}|{_group_text(outcome, 'PASS_TO_PASS')}|"
        )
    lines += [
        "",
        "## 运行指标",
        "",
        "|任务|重复|model_rounds|tool_calls|工具成功/总数（比例）|usage 输入 / 输出 Token|",
        "|---|---:|---:|---:|---|---|",
    ]
    for row in summary["rows"]:
        usage = row.get("usage", {})
        lines.append(
            f"|{row['task_id']}|{row['repeat']}|{row.get('model_rounds', '未知')}|"
            f"{row.get('tool_calls', '未知')}|{_tool_text(row)}|"
            f"{_run_usage_text(usage, 'input_tokens')} / "
            f"{_run_usage_text(usage, 'output_tokens')}|"
        )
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
        "Token 仅取实际 API usage；未知值不补零。工具成功率按成功次数/总次数加权汇总。",
        "没有工具调用时比例为 N/A。旧工件无法可靠恢复成功次数时显示未知。",
        "Agent 工件与隐藏评分输出分开保存，评分结果不回传模型。",
        "",
    ]
    from repoharness.evaluation.reporting import context_lines, reliability_lines

    lines.extend(reliability_lines(summary))
    lines.extend(context_lines(summary))
    return "\n".join(lines)
