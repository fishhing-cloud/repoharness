"""兼容旧校准演示入口，复用独立评测配置和公共环境服务，不调用模型。"""

from pathlib import Path

from repoharness.evaluation.benchmark import BenchmarkRunner
from repoharness.evaluation.config import load_benchmark_config


def main() -> int:
    """读取 benchmark-fix.json，明确强制校准，避免示例意外调用付费模型。"""
    project = Path(__file__).resolve().parents[1]
    config = load_benchmark_config(project / "benchmark-fix.json")
    config = config.model_copy(update={"operation": "calibrate", "predictions": {}})
    runner = BenchmarkRunner(config)
    summary = runner.run()
    print(f"校准结果：{runner.directory / 'summary.md'}")
    return 0 if summary["calibrated_runs"] == summary["planned_runs"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
