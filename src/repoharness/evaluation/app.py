"""独立评测应用入口，读取评测配置，不加载日常工作模式和工作目录。"""

import os
from pathlib import Path

from dotenv import dotenv_values

from repoharness.evaluation.benchmark import BenchmarkRunner
from repoharness.evaluation.config import load_benchmark_config
from repoharness.settings import load_model_settings


def main(project_dir: Path | None = None) -> int:
    """直接运行评测；run 调用 Agent，Review 的 LLM 复评分也需要模型连接。"""
    project_dir = (project_dir or Path.cwd()).resolve()
    values = dotenv_values(project_dir / ".env")
    name = (
        os.getenv("REPOHARNESS_BENCHMARK_CONFIG")
        or values.get("REPOHARNESS_BENCHMARK_CONFIG")
        or "benchmark-fix.json"
    )
    path = Path(name).expanduser()
    if not path.is_absolute():
        path = project_dir / path
    try:
        config = load_benchmark_config(path)
        model = (
            load_model_settings(project_dir, values=values)
            if config.operation == "run"
            or (
                config.dataset == "reviewbench"
                and config.operation == "score"
                and config.review.matching == "llm"
            )
            else None
        )
        runner = BenchmarkRunner(config, model=model)
        print(f"独立评测 | {config.dataset} | {config.operation}")
        print(f"结果目录：{runner.directory}")
        summary = runner.run()
    except (ValueError, OSError) as error:
        print(f"评测配置提示：{error}")
        return 2
    report = runner.directory / "summary.md"
    if report.is_file():
        print(f"结果：{report}")
    else:
        print(f"未生成 summary.md；完整状态与故障记录：{runner.directory / 'summary.json'}")
    if not summary["complete"]:
        return 130
    if summary["environment_errors"] or summary["evaluation_errors"]:
        return 2
    if config.operation == "calibrate" and summary["calibrated_runs"] != summary["attempted_runs"]:
        return 1
    if not summary["report_ready"]:
        return 2
    return 0
