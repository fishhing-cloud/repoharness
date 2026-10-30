"""容器内固定入口：复制只读输入到 tmpfs，再执行可信配置给出的参数数组。"""

import json
import os
import runpy
import shutil
import sys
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
    descriptor = Path("/opt/repoharness/environment.json")
    if descriptor.is_file():
        # 只有自动准备镜像包含此可信描述；依赖与任务源码始终分开。
        runtime = runpy.run_path("/opt/repoharness/container_setup.py")
        try:
            target, environment = runtime["prepare_runtime"](
                target, json.loads(descriptor.read_text(encoding="utf-8")), environment
            )
        except Exception as error:
            # 独立标记环境绑定失败，避免与缺陷导致的测试失败混为一谈。
            print("REPOHARNESS_ENVIRONMENT_ERROR: " + str(error), file=sys.stderr)
            raise SystemExit(120) from error
        os.chdir(target)
    os.execvpe(argv[0], argv, environment)


if __name__ == "__main__":
    main()
