"""直接运行本文件，使用真实 Docker 验收副本、权限和测试隔离；不调用模型 API。"""

import json
import tempfile
from pathlib import Path

from repoharness.contracts import ToolCall
from repoharness.execution.config import load_task_config
from repoharness.execution.docker_runner import DockerTestRunner
from repoharness.permissions.policy import PermissionPolicy
from repoharness.tools.edit_file import EditFileTool
from repoharness.tools.registry import ToolRegistry
from repoharness.tools.run_tests import RunTestsTool
from repoharness.workspaces.copy_workspace import create_workspace, file_manifest


def main() -> int:
    """跑通原版失败→Review 拒绝编辑→Fix 修改副本→容器通过，保存真实状态证据。"""
    root = Path(__file__).resolve().parents[1]
    source = root / "examples/day03_repo"
    original = file_manifest(source)
    config = load_task_config(root / "task-config.example.json")
    task = create_workspace(source, Path(tempfile.gettempdir()) / "repoharness-runs")
    runner = DockerTestRunner(task, config)
    review = PermissionPolicy(task, "review", config)
    fix = PermissionPolicy(task, "fix", config)
    arguments = json.dumps(
        {
            "path": "calculator.py",
            "old_text": "return left * right",
            "new_text": "return left / right",
        }
    )
    denied = ToolRegistry([EditFileTool(task)], policy=review).execute(
        ToolCall(id="review-edit", name="edit_file", arguments=arguments)
    )
    assert denied.error_type == "permission_denied"
    print("Review 写入拒绝：通过", flush=True)
    first = runner.execute("unit")
    print(f"修复前容器结果：{first.error_type}, exit={first.exit_code}", flush=True)
    if first.error_type != "tests_failed":
        print(first.output, flush=True)
        return 1
    registry = ToolRegistry([EditFileTool(task), RunTestsTool(task, runner)], policy=fix)
    changed = registry.execute(ToolCall(id="fix-edit", name="edit_file", arguments=arguments))
    assert changed.ok, changed.output
    second = runner.execute("unit")
    print(f"修复后容器结果：ok={second.ok}, exit={second.exit_code}", flush=True)
    print(second.output, flush=True)
    unchanged = original == file_manifest(source)
    ephemeral = not (task.path / "temporary-result.txt").exists()
    assert first.workspace_version != second.workspace_version
    assert unchanged and ephemeral
    assert second.ok, second.model_dump_json()
    assert second.isolation["NetworkMode"] == "none"
    assert second.isolation["ReadonlyRootfs"] is True
    assert second.isolation["Privileged"] is False
    report = {
        "status": "passed",
        "source_unchanged": unchanged,
        "test_outputs_not_written_back": ephemeral,
        "review_write_denied": True,
        "workspace": str(task.path),
        "run_dir": str(task.run_dir),
        "before": first.model_dump(),
        "after": second.model_dump(),
        "api_calls": 0,
    }
    output = root / "artifacts/day03-acceptance.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"第三天真实验收通过，报告：{output}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
