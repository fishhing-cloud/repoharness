"""将 SWE-bench Lite 公开 Issue 接入公共评测协议，答案仅由独立评分器读取。"""

import json
from pathlib import Path
from typing import Any

from repoharness.environments.manager import load_hint
from repoharness.evaluation.datasets import BenchmarkCase
from repoharness.evaluation.fix import FixEvaluator
from repoharness.execution.config import TaskConfig, load_task_config
from repoharness.execution.docker_cli import DockerCLI
from repoharness.fix.input import load_fix_input
from repoharness.tasks.runner import RunArtifact
from repoharness.workspaces.manifest_compat import matches_saved_files


class SWEBenchLiteAdapter:
    """适配已下载的数据包布局；load 不打开 evaluation/ 下的原始答案记录。"""

    def __init__(self, dataset_dir: Path) -> None:
        """固定本地数据根目录，不在运行中拉取数据或未来仓库历史。"""
        self.root = dataset_dir.resolve()

    def load(self, task_id: str) -> BenchmarkCase:
        """读取公开 Issue、测试入口和 environment.json，生成普通 Fix 任务。"""
        directory = self.root / "tasks/fix" / task_id
        repo = directory / "repo"
        if (
            not directory.resolve().is_relative_to(self.root / "tasks/fix")
            or not repo.is_dir()
            or not repo.resolve().is_relative_to(directory.resolve())
        ):
            raise ValueError("数据集任务仓库不存在或路径越界")
        issue_path = directory / "issue.json"
        load_fix_input(issue_path)
        config_path = directory / "task-config.example.json"
        execution = load_task_config(config_path if config_path.is_file() else None)
        hint_path = directory / "environment.json"
        hint = load_hint(hint_path if hint_path.is_file() else None)
        return BenchmarkCase(
            task_id,
            directory,
            repo,
            "fix",
            issue_path,
            None,
            execution,
            hint,
            "请修复固定 Issue 描述中的缺陷，只修改获准生产文件，运行可见测试并提交修复。",
        )

    def evaluate(
        self, case: BenchmarkCase, artifact: RunArtifact, output: Path, cli: DockerCLI
    ) -> dict[str, Any]:
        """验证工件来源再评分，避免把其他仓库或其他 Issue 的补丁记到本任务。"""
        if artifact.mode != case.mode:
            raise ValueError("运行工件模式与数据集任务不一致")
        manifest = json.loads((artifact.run_dir / "manifest.json").read_text(encoding="utf-8"))
        if not matches_saved_files(case.repo, manifest.get("git_blobs", manifest["files"])):
            raise ValueError("运行工件与任务的初始仓库快照不一致")
        expected = load_fix_input(case.fix_input) if case.fix_input else None
        actual = load_fix_input(artifact.run_dir / "fix-input.json")
        if expected != actual:
            raise ValueError("运行工件与固定 Issue 输入不一致")
        with (artifact.run_dir / "patch.diff").open("rb") as stream:
            raw = stream.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError("评测补丁超过1 MiB上限")
        return FixEvaluator(case.directory, artifact.execution, cli).evaluate(
            raw.decode("utf-8"),
            output,
            artifact.result,
        )

    def calibrate(
        self, case: BenchmarkCase, config: TaskConfig, output: Path, cli: DockerCLI
    ) -> dict[str, Any]:
        """参考答案仅传给评分器；校准结果与 Agent 运行结果分开保存。"""
        evaluator = FixEvaluator(case.directory, config, cli)
        base = evaluator.evaluate("", output / "unfixed")
        reference = evaluator.evaluate("", output / "reference", reference=True)
        ok = (
            base["status"] == "unresolved"
            and base.get("FAIL_TO_PASS", {}).get("all_satisfied") is False
            and reference["status"] == "resolved"
        )
        status = (
            "environment_error"
            if any(item["status"] == "environment_error" for item in (base, reference))
            else "evaluation_error"
            if any(item["status"] == "evaluation_error" for item in (base, reference))
            else "calibrated"
            if ok
            else "calibration_failed"
        )
        return {
            "status": status,
            "calibrated": ok,
            "resolved": None,
            "unfixed": base,
            "reference": reference,
            "note": "仅校准环境与评测器，不属于 Agent 解题结果",
        }
