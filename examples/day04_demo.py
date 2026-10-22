"""直接运行：离线脚本模型驱动真实 Loop 和工具，默认用真实 Docker 核验人工案例。"""

import json
import shutil
import tempfile
from collections.abc import Sequence
from pathlib import Path
from unittest.mock import patch

from repoharness.app import build_runtime
from repoharness.contracts import Message, ModelResponse, ToolCall, ToolDefinition
from repoharness.execution.config import load_task_config
from repoharness.execution.docker_runner import DockerTestRunner
from repoharness.models.model_client import ModelClient, ModelError
from repoharness.review.report import write_json
from repoharness.review.session import ReviewSession
from repoharness.settings import Settings


class DemoReviewer(ModelClient):
    """只演示控制流，按脚本行动；不创建 SDK 客户端、不请求模型、不代表模型能力。"""

    def __init__(self, run_docker: bool) -> None:
        """记录演示阶段，可选择执行已配置的真实容器入口。"""
        self.step = 0
        self.run_docker = run_docker

    def complete(
        self, messages: Sequence[Message], tools: Sequence[ToolDefinition]
    ) -> ModelResponse:
        """演示提前结束被阻止、读取证据、错误引用被拒绝及修正后完成。"""
        self.step += 1
        if self.step == 1:
            return ModelResponse(content="已完成审查。")
        if self.step == 2:
            return self.calls(("get_review_diff", {}))
        if self.step == 3:
            actions = [
                ("get_review_diff", {"path": "pricing/checkout.py"}),
                ("read_review_file", {"side": "head", "path": "pricing/checkout.py"}),
                ("read_review_file", {"side": "head", "path": "pricing/policy.py"}),
                ("read_review_file", {"side": "base", "path": "pricing/checkout.py"}),
            ]
            if self.run_docker:
                actions.append(("run_tests", {"entry": "unit"}))
            return self.calls(*actions)
        if self.step in {4, 5}:
            evidence = []
            primary = None
            for message in messages:
                if message.role == "tool":
                    outer = json.loads(message.content or "{}")
                    try:
                        item = json.loads(outer.get("output", ""))
                    except (ValueError, TypeError):
                        continue
                    if isinstance(item, dict) and item.get("id", "").startswith("ev_"):
                        evidence.append(item["id"])
                        if item["side"] == "head" and item["path"] == "pricing/checkout.py":
                            primary = item
            if primary is None:
                raise ModelError("演示未取得预期代码证据。")
            line = primary["start_line"] + next(
                i
                for i, text in enumerate(primary["quote"].splitlines())
                if "return subtotal_cents -" in text
            )
            finding = {
                "path": "pricing/checkout.py",
                "side": "head",
                "start_line": line,
                "end_line": line,
                "severity": "high",
                "title": "会员折扣把百分比当作固定金额扣减",
                "description": "折扣常量的 20 表示百分数，head 却直接从分金额扣除。",
                "impact": "10000 分订单应收 8000 分，实际收取 9980 分，导致会员被多收费。",
                "suggestion": "恢复百分比计算，并保留已有的不同订单金额回归测试。",
                "evidence_ids": ["ev_not_issued"] if self.step == 4 else evidence,
            }
            return self.calls(
                (
                    "submit_findings",
                    {
                        "summary": "发现一处会员折扣计算回归，代码引用已经过程序校验。",
                        "findings": [finding],
                        "limitations": [
                            "人工案例和脚本模型仅验证工程链路，不用于测量模型审查效果。"
                        ],
                    },
                )
            )
        if self.step == 6:
            return ModelResponse(content="已提交一条带固定版本代码证据的 finding，请查看审查报告。")
        raise ModelError("演示脚本已结束，不能把额外模型请求伪装为真实推理。")

    def calls(self, *actions: tuple[str, dict[str, object]]) -> ModelResponse:
        """给当前阶段的工具批次生成独立 ID，继续使用真实 Registry 顺序执行。"""
        return ModelResponse(
            finish_reason="tool_calls",
            tool_calls=[
                ToolCall(
                    id=f"demo-{self.step}-{index}",
                    name=name,
                    arguments=json.dumps(arguments, ensure_ascii=False),
                )
                for index, (name, arguments) in enumerate(actions)
            ],
        )


def run_demo(*, run_docker: bool = True, output_dir: Path | None = None) -> dict[str, object]:
    """用独立副本完成一次审查；导出报告和工程验收证据，原始两侧目录不修改。"""
    root = Path(__file__).resolve().parents[1]
    settings = Settings(
        api_key="offline-demo-no-api-call",
        api_format="openai",
        model="scripted-demo",
        base_url="https://example.invalid",
        workspace=root / "examples/day04_review/head",
        task_mode="review",
        task_config_path=root / "task-config.review.example.json",
        review_config_path=root / "review-input.example.json",
        runs_dir=Path(tempfile.gettempdir()) / "repoharness-day04-runs",
    )
    # 仅演示时替换模型构造器，应用接口、Loop 和工具都使用真实实现。
    with patch("repoharness.app.ModelClient", return_value=DemoReviewer(run_docker)):
        runtime = build_runtime(settings)
    review = runtime.completion_validator
    assert isinstance(review, ReviewSession)
    base_result = None
    if run_docker:
        base_result = DockerTestRunner(
            review.snapshot.base, load_task_config(settings.task_config_path)
        ).execute("unit")
        if not base_result.ok:
            raise RuntimeError("Base 环境或测试未通过：" + base_result.model_dump_json())
        print("Base：容器中 4 项测试通过。", flush=True)
    result = runtime.run("请审查这次固定变更，提交带有代码证据的问题报告。")
    assert result.status == "completed", result.model_dump_json()
    assert review.submission is not None and len(review.submission.findings) == 1
    assert "unknown_evidence" in review.tool_errors
    assert review.snapshot.head.original_unchanged()
    assert review.snapshot.base.original_unchanged()
    review.snapshot.assert_unchanged()
    if run_docker:
        assert review.test_runs and review.test_runs[-1].error_type == "tests_failed"
        assert review.test_runs[-1].exit_code == 1
        assert review.test_runs[-1].workspace_version == review.snapshot.head_version
    output = output_dir or root / "artifacts/day04-review"
    output.mkdir(parents=True, exist_ok=True)
    for name in (
        "run-config.json",
        "session.json",
        "result.md",
        "review-input.json",
        "review-evidence.json",
        "findings.json",
        "report.md",
        "run.json",
    ):
        shutil.copyfile(review.run_dir / name, output / name)
    acceptance: dict[str, object] = {
        "status": "passed",
        "source_kind": "synthetic",
        "model_kind": "offline_scripted",
        "api_calls": 0,
        "docker_executed": run_docker,
        "base_tests": base_result.model_dump() if base_result else None,
        "head_tests": [test.model_dump() for test in review.test_runs],
        "finding_count": 1,
        "invalid_evidence_rejected": True,
        "premature_completion_rejected": any(
            message.role == "user" and "完成校验未通过" in (message.content or "")
            for message in result.messages
        ),
        "source_unchanged": True,
        "snapshot_unchanged": True,
        "run_dir": str(review.run_dir),
        "note": "工程验收，不是模型效果 Benchmark。",
    }
    write_json(output / "acceptance.json", acceptance)
    print("第四天审查链路通过，报告：" + str(output / "report.md"), flush=True)
    return acceptance


if __name__ == "__main__":
    run_demo()
