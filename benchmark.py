"""在 repo Conda 解释器中直接运行本文件，启动独立数据集评测。"""

from pathlib import Path

from repoharness.evaluation.app import main

if __name__ == "__main__":
    raise SystemExit(main(project_dir=Path(__file__).resolve().parent))
