"""把程序记录的补丁、测试和停止状态渲染为可阅读的修复报告。"""

from typing import Any


def render_report(data: dict[str, Any]) -> str:
    """明确区分可见测试验证、运行是否完成和未进行的独立正确性评测。"""
    task = data["task"]
    lines = [
        "# RepoHarness 修复报告",
        "",
        f"- 运行状态：{data['status']}",
        f"- 当前补丁通过提交验证：{data['verification']['current_patch_verified']}",
        f"- 原仓库保持不变：{data['source_unchanged']}",
        f"- 初始版本：`{data['base_version']}`",
        f"- 补丁版本：`{data['workspace_version']}`",
        "- 补丁文件：patch.diff（相对于初始仓库，a/、b/ 路径）",
        "",
        "## 缺陷描述",
        "",
        f"任务：{task['task_id']} — {task['title']}",
        "",
        data.get("issue") or "尚未收到用户任务。",
        "",
    ]
    if task["reproduction"]:
        lines.extend(["## 复现步骤", ""])
        lines.extend(f"{index}. {step}" for index, step in enumerate(task["reproduction"], 1))
        lines.append("")
    if task["expected_behavior"]:
        lines.extend(["## 预期行为", "", task["expected_behavior"], ""])
    lines.extend([f"来源类型：{task['source_kind']}", ""])
    if task["source_url"]:
        lines.extend([f"来源：{task['source_url']}", ""])
    lines.extend(["## 修复说明", "", data["summary"], ""])
    lines.extend(f"- {change}" for change in data["changes"])
    lines.extend(["", "## 修改文件", ""])
    lines.extend(f"- `{item['path']}`：{item['kind']}" for item in data["changed_files"])
    if not data["changed_files"]:
        lines.append("尚无实际修改。")
    lines.extend(["", "## 测试反馈", ""])
    if data["verification"].get("status") == "environment_blocked":
        lines.extend(["**补丁已提交，但环境准备失败，测试未验证；不代表修复成功。**", ""])
    targets = data["verification"].get("requested_targets", [])
    lines.extend(
        [
            "提交验证范围："
            + (", ".join(f"`{target}`" for target in targets) if targets else "仓库默认测试"),
            "",
        ]
    )
    for label, key in (("Agent 调用", "test_runs"), ("提交时重新验证", "verification_runs")):
        for test in data[key]:
            lines.append(
                f"- {label} `{test['entry']}`：ok={test['ok']}，exit={test['exit_code']}，"
                f"error={test['error_type']}，版本 `{test['workspace_version']}`；"
                f"完整输出：`{test['report_path']}`"
            )
            if test["output"]:
                # 报告保留输出预览，完整输出留在版本化容器执行工件中。
                lines.extend(["", "~~~~text", test["output"][:4000], "~~~~", ""])
            if (test.get("selection") or {}).get("collect_only"):
                lines.append("  本次仅收集测试名称，没有执行测试，不能作为通过依据。")
    if not data["test_runs"] and not data["verification_runs"]:
        lines.append("测试尚未执行，不代表测试通过。")
    if runtime := data.get("runtime"):
        rate = runtime.get("tool_success_rate")
        formatted = f"{rate:.2%}" if rate is not None else "N/A"
        lines.extend(
            [
                "",
                "## 运行统计",
                "",
                f"- model_rounds：{runtime['rounds']}；tool_calls：{runtime['tool_calls']}；"
                f"工具调用成功率：{runtime.get('tool_success_count')}/{runtime['tool_calls']}"
                f"（{formatted}）。",
            ]
        )
    lines.extend(["", "## 未解决事项与边界", ""])
    lines.extend(f"- {issue}" for issue in data["unresolved_issues"])
    lines.extend(f"- 补丁约束失败：{issue}" for issue in data["violations"])
    evaluation = data.get("correctness_evaluation")
    if isinstance(evaluation, dict):
        lines.append(f"- 独立评测：{evaluation['status']}；详细结果：{evaluation['report']}。")
    else:
        lines.append("- 仅验证所选范围或仓库默认的可见测试，未执行隐藏测试或独立 Evaluator。")
    lines.extend(
        [
            "- 测试通过不能充分证明缺陷完全修好；不能据此声称真实模型修复成功率。",
            "- 补丁供人工检查，本程序不会自动写回原仓库。",
            "",
        ]
    )
    if data.get("error"):
        lines.extend(["## 停止原因", "", data["error"], ""])
    return "\n".join(lines)
