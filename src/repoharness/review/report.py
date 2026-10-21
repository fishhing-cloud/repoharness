"""用程序模板生成审查报告，模型只提交结构化数据，不直接写 Markdown 文件。"""

import html
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any


def atomic_write(path: Path, content: str) -> None:
    """在工件目录原子替换单个文件，避免异常中断留下半份 JSON 或 Markdown。"""
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=".review-", delete=False
        ) as stream:
            temporary = Path(stream.name)
            stream.write(content)
        os.replace(temporary, path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def write_json(path: Path, value: Any) -> None:
    """序列化可审计的 JSON 数据，保留中文并使用原子文件替换。"""
    atomic_write(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def code_block(value: str) -> str:
    """根据内容选择足够长的代码围栏，避免仓库中的反引号破坏报告结构。"""
    runs = re.findall(chr(96) + "+", value)
    fence = chr(96) * max(3, max((len(run) + 1 for run in runs), default=3))
    return fence + "\n" + value + "\n" + fence


def render_report(data: dict[str, Any]) -> str:
    """渲染版本、finding、原始证据和测试状态，显式说明未进行正确性打分。"""
    task = data["task"]
    lines = [
        "# RepoHarness 代码审查报告",
        "",
        "任务：" + html.escape(task["title"]),
        "",
        "运行状态：" + data["status"],
        "输入类型：" + task["input_kind"] + "；来源：" + task["source_kind"],
        "Base：" + task["base"]["version"],
        "Head：" + task["head"]["version"],
        "",
        "说明：本报告检查结构、定位和证据引用，不代表已证明所有问题成立。",
        "未发现问题不等于没有缺陷；测试未运行时不会标记为通过。",
        "",
        "## 审查结论",
        "",
        html.escape(data["summary"]),
        "",
        f"Finding 数量：{len(data['findings'])}",
        f"已访问 diff 文件：{len(data['diff_paths_read'])}/{len(task['changed_files'])} 个变更文件",
        "",
    ]
    evidence = {record["id"]: record for record in data["evidence"]}
    for index, finding in enumerate(data["findings"], 1):
        lines.extend(
            [
                f"## {index}. [{finding['severity']}] " + html.escape(finding["title"]),
                "",
                f"定位：{finding['side']} / {html.escape(finding['path'])}:"
                f"{finding['start_line']}-{finding['end_line']}",
                "",
                "问题：" + html.escape(finding["description"]),
                "",
                "影响：" + html.escape(finding["impact"]),
                "",
                "建议：" + html.escape(finding["suggestion"]),
                "",
                "### 代码证据",
                "",
            ]
        )
        for identifier in finding["evidence_ids"]:
            record = evidence[identifier]
            lines.extend(
                [
                    f"{identifier} — {record['side']} / {html.escape(record['path'])}:"
                    f"{record['start_line']}-{record['end_line']}",
                    "文件 SHA-256：" + record["file_sha256"],
                    "",
                    code_block(record["quote"]),
                    "",
                ]
            )
    lines.extend(["## 测试执行记录", ""])
    if not data["test_runs"]:
        lines.append("未运行测试。")
    for test in data["test_runs"]:
        lines.extend(
            [
                f"- 入口：{test['entry']}；ok={test['ok']}；退出码={test['exit_code']}；"
                f"错误类型={test['error_type']}",
                "  工作区版本：" + test["workspace_version"],
                "  原始记录：" + test["report_path"],
            ]
        )
    lines.extend(["", "## 限制与未解决事项", ""])
    limitations = data["limitations"] or ["未额外声明；不代表不存在未知限制。"]
    lines.extend("- " + html.escape(item) for item in limitations)
    if data.get("runtime"):
        lines.extend(
            ["", "## 运行统计", "", code_block(json.dumps(data["runtime"], ensure_ascii=False))]
        )
    return "\n".join(lines) + "\n"
