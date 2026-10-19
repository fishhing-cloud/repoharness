"""封装 Docker 元数据操作，兼容原生 CLI 与 Windows 的既有 WSL Docker。"""

import os
import shutil
import subprocess
from pathlib import Path
from typing import Literal

from repoharness.tools.base import ToolError


class DockerCLI:
    """只构造参数数组，不经过 Shell；不会把模型文本拼进宿主命令。"""

    def __init__(
        self, backend: Literal["auto", "native", "wsl"] = "auto", distro: str = "Ubuntu"
    ) -> None:
        """选择运行后端；未安装时保留不可用状态，读取工具仍可正常使用。"""
        if backend not in {"auto", "native", "wsl"}:
            raise ValueError("Docker backend 必须是 auto、native 或 wsl")
        native = shutil.which("docker")
        self.wsl = backend == "wsl" or (backend == "auto" and not native and os.name == "nt")
        self.prefix = (
            ["wsl.exe", "-d", distro, "-u", "root", "--exec", "docker"]
            if self.wsl
            else ([native] if native else [])
        )
        self.wsl_prefix = ["wsl.exe", "-d", distro, "-u", "root", "--exec"]

    def run(
        self, arguments: list[str], *, timeout: float = 15, check: bool = True
    ) -> subprocess.CompletedProcess[str]:
        """运行受控 Docker 元数据命令；不把宿主环境变量主动传入容器。"""
        if not self.prefix:
            raise ToolError("docker_unavailable", "未找到 Docker；不会退回宿主机运行测试。")
        try:
            result = subprocess.run(
                self.prefix + arguments,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                shell=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise ToolError(
                "docker_unavailable", "Docker CLI 或守护进程不可用，请先准备 Docker。"
            ) from error
        if check and result.returncode:
            raise ToolError("docker_error", "Docker 操作失败，请检查服务、镜像和挂载配置。")
        return result

    def mount_path(self, path: Path) -> str:
        """将 Windows 目录转换为 WSL 路径，拒绝会改变 mount 选项语义的字符。"""
        raw = str(path.resolve())
        if any(char in raw for char in (",", "\n", "\r")):
            raise ToolError("invalid_path", "Docker 挂载路径不能包含逗号或换行。")
        if not self.wsl:
            return raw
        try:
            result = subprocess.run(
                self.wsl_prefix + ["wslpath", "-a", "-u", path.resolve().as_posix()],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
                check=True,
                shell=False,
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise ToolError("docker_unavailable", "无法把工作副本路径转换到 WSL。") from error
        converted = result.stdout.strip()
        if not converted.startswith("/") or any(c in converted for c in (",", "\n", "\r")):
            raise ToolError("invalid_path", "WSL 返回了无效的挂载路径。")
        return converted
