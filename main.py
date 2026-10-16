"""直接在 IDE 中运行这个文件，或执行 python main.py。"""

from pathlib import Path

from repoharness.app import main

if __name__ == "__main__":
    raise SystemExit(main(project_dir=Path(__file__).resolve().parent))
