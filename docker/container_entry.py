"""容器内固定入口：复制只读输入到 tmpfs，再执行可信配置给出的参数数组。"""

import json
import os
import shutil
from pathlib import Path


def main() -> None:
    """只在容器内部执行，测试产生的文件保留在临时层，不写回宿主副本。"""
    spec = json.loads(Path("/control/spec.json").read_text(encoding="utf-8"))
    argv = spec["argv"]
    if (
        not isinstance(argv, list)
        or not argv
        or any(not isinstance(arg, str) or not arg for arg in argv)
    ):
        raise ValueError("测试命令必须是非空字符串数组")
    target = Path("/work/repo")
    shutil.copytree("/input", target, symlinks=True)
    os.chdir(target)
    environment = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": "/tmp",
        "TMPDIR": "/tmp",
        "LANG": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUNBUFFERED": "1",
        "REPOHARNESS_TEST_CONTAINER": "1",
    }
    os.execvpe(argv[0], argv, environment)


if __name__ == "__main__":
    main()
