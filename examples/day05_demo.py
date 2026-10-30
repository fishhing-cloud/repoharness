"""直接运行：脚本模型驱动真实 Fix 循环，实际 Docker 失败、修正和提交重测。"""

import json
import shutil
import tempfile
from collections.abc import Sequence
from pathlib import Path
from unittest.mock import patch

from repoharness.app import build_runtime
from repoharness.contracts import Message, ModelResponse, ToolCall, ToolDefinition, ToolResult
from repoharness.fix.session import FixSession
from repoharness.models.model_client import ModelClient, ModelError
from repoharness.sessions.artifacts import write_json
from repoharness.settings import Settings


class DemoFixer(ModelClient):
    """只演示工程控制流，不调用模型 API，不把预设代码修复声称为模型能力。"""

    def __init__(self) -> None:
        """初始化脚本阶段，使用真实工具返回的反馈校验后续动作。"""
        self.step = 0

    def complete(
        self, messages: Sequence[Message], tools: Sequence[ToolDefinition]
    ) -> ModelResponse:
        """展示提前结束被拒绝、错误修改被测试拒绝，再修正并提交最新补丁。"""
        self.step += 1
        if self.step == 1:
            return ModelResponse(content="修复已经完成。")
        if self.step == 2:
            return self.calls(
                ("read_file", {"path": "pricing/checkout.py", "line_numbers": True}),
                ("read_file", {"path": "pricing/policy.py"}),
                ("run_tests", {"targets": []}),
            )
        if self.step == 3:
            result = last_tool_result(messages)
            if result.get("ok") or "tests_failed" not in str(result):
                raise ModelError("演示必须先复现原始缺陷，环境失败不能当成缺陷复现。")
            return self.calls(
                (
                    "edit_file",
                    {
                        "path": "pricing/checkout.py",
                        "old_text": "return subtotal_cents - MEMBER_DISCOUNT_PERCENT",
                        "new_text": "return subtotal_cents * MEMBER_DISCOUNT_PERCENT // 100",
                    },
                ),
                (
                    "submit_fix",
                    {
                        "summary": "尝试恢复百分比计算（故意保留错误）。",
                        "changes": ["将固定扣减改为百分比计算"],
                        "unresolved_issues": [],
                    },
                ),
            )
        if self.step == 4:
            result = last_tool_result(messages)
            if result.get("error_type") != "fix_verification_failed":
                raise ModelError("错误补丁没有获得预期的真实测试失败反馈。")
            return self.calls(
                (
                    "edit_file",
                    {
                        "path": "pricing/checkout.py",
                        "old_text": "return subtotal_cents * MEMBER_DISCOUNT_PERCENT // 100",
                        "new_text": (
                            "return subtotal_cents * (100 - MEMBER_DISCOUNT_PERCENT) // 100"
                        ),
                    },
                ),
                ("run_tests", {"targets": []}),
                ("get_fix_diff", {}),
            )
        if self.step == 5:
            return self.calls(
                (
                    "submit_fix",
                    {
                        "summary": "修复会员百分比折扣的计费回归。",
                        "changes": ["按应付比例计算订单金额，保留非会员和负数输入处理。"],
                        "unresolved_issues": ["只验证四项现有可见测试，尚未运行独立隐藏评测。"],
                    },
                )
            )
        if self.step == 6:
            if not last_tool_result(messages).get("ok"):
                raise ModelError("最终补丁未通过提交验证。")
            return ModelResponse(content="已修复会员折扣计算，提交时四项测试重新通过，补丁已导出。")
        raise ModelError("演示脚本已结束。")

    def calls(self, *actions: tuple[str, dict[str, object]]) -> ModelResponse:
        """构造顺序工具批次，工具实现、权限、测试和日志均保留真实代码。"""
        return ModelResponse(
            finish_reason="tool_calls",
            tool_calls=[
                ToolCall(
                    id=f"day05-{self.step}-{index}",
                    name=name,
                    arguments=json.dumps(arguments, ensure_ascii=False),
                )
                for index, (name, arguments) in enumerate(actions)
            ],
        )


def last_tool_result(messages: Sequence[Message]) -> dict[str, object]:
    """读取真实 Conversation 中的最后工具结果，日志的展示格式不参与模型消息处理。"""
    latest = next(message for message in reversed(messages) if message.role == "tool")
    if not isinstance(latest.content, ToolResult):
        raise ModelError("工具消息没有保留结构化 ToolResult。")
    return latest.content.model_dump(mode="json")


def run_demo(*, output_dir: Path | None = None) -> dict[str, object]:
    """复用第四天的人工缺陷，不新增独立 Benchmark 计数；使用已有 Docker 镜像。"""
    root = Path(__file__).resolve().parents[1]
    settings = Settings(
        api_key="offline-demo-no-api-call",
        api_format="openai",
        model="scripted-demo",
        base_url="https://example.invalid",
        task_mode="fix",
        workspace=root / "examples/day04_review/head",
        task_config_path=root / "task-config.example.json",
        fix_config_path=root / "fix-input.example.json",
        runs_dir=Path(tempfile.gettempdir()) / "repoharness-day05-runs",
    )
    with patch("repoharness.tasks.runner.ModelClient", return_value=DemoFixer()):
        runtime = build_runtime(settings)
    fix = runtime.completion_validator
    assert isinstance(fix, FixSession)
    result = runtime.run("开始修复已加载的 Issue，保持测试文件不变。")
    assert result.status == "completed", result.model_dump_json()
    assert fix.workspace.original_unchanged()
    assert fix.test_runs[0].error_type == "tests_failed"
    assert fix.test_runs[-1].ok and fix.test_runs[-1].exit_code == 0
    assert len(fix.verification_runs) == 2
    assert fix.verification_runs[0].error_type == "tests_failed"
    assert fix.verification_runs[-1].ok and fix.verification_runs[-1].exit_code == 0
    assert fix.verified_version == fix.workspace.version()
    assert fix.test_runs[-1].workspace_version == fix.verification_runs[-1].workspace_version
    assert fix.test_runs[-1].container_id != fix.verification_runs[-1].container_id
    assert fix.attempts == 2 and fix.revision == 1
    data = json.loads((fix.run_dir / "fix-result.json").read_text(encoding="utf-8"))
    assert [item["path"] for item in data["changed_files"]] == ["pricing/checkout.py"]
    tests_unchanged = all(
        (fix.workspace.path / name).read_bytes() == (fix.workspace.source / name).read_bytes()
        for name in fix.workspace.source_manifest
        if name.startswith("tests/")
    )
    assert tests_unchanged
    premature_rejected = any(
        message.role == "user" and "完成校验未通过" in (message.content or "")
        for message in result.messages
    )
    assert premature_rejected
    output = output_dir or root / "artifacts/day05-fix"
    output.mkdir(parents=True, exist_ok=True)
    for filename in (
        "fix-input.json",
        "patch.diff",
        "fix-result.json",
        "report.md",
        "run-config.json",
        "run.json",
        "session.json",
        "events.jsonl",
        "result.md",
        "manifest.json",
    ):
        shutil.copyfile(fix.run_dir / filename, output / filename)
    for execution in fix.test_runs + fix.verification_runs:
        shutil.copyfile(execution.report_path, output / Path(execution.report_path).name)
    acceptance: dict[str, object] = {
        "status": "passed",
        "source_kind": "synthetic",
        "case_reused_from": "day04_review/head",
        "model_kind": "offline_scripted",
        "api_calls": 0,
        "docker_executed": True,
        "source_unchanged": True,
        "tests_unchanged": tests_unchanged,
        "premature_completion_rejected": premature_rejected,
        "wrong_patch_rejected": True,
        "latest_patch_retested": True,
        "submission_attempts": fix.attempts,
        "test_runs": [item.model_dump(mode="json") for item in fix.test_runs],
        "verification_runs": [item.model_dump(mode="json") for item in fix.verification_runs],
        "run_dir": str(fix.run_dir),
        "note": "真实容器工程验收；脚本修复不代表真实模型效果，未使用隐藏测试。",
    }
    write_json(output / "acceptance.json", acceptance)
    print("第五天修复链路通过，补丁：" + str(output / "patch.diff"), flush=True)
    return acceptance


if __name__ == "__main__":
    run_demo()
