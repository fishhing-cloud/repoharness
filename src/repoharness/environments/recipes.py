"""将审计过的环境计划转换为镜像构建文件，外部文本不拼入宿主命令。"""

import json
import re

from repoharness.environments.schemas import EnvironmentError, EnvironmentPlan


def dockerfile(plan: EnvironmentPlan, *, prebuilt: bool = False) -> str:
    """使用 exec-form RUN 安装依赖；现成镜像只增加当前 Runner 所需的可信入口。"""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./:@+-]*", plan.base_image):
        raise EnvironmentError("invalid_base_image", "基础镜像引用不合法")
    for package in plan.system_packages:
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.+-]*", package):
            raise EnvironmentError("invalid_system_package", "系统依赖名称不合法")
    lines = [
        f"FROM {plan.base_image}",
        "USER root",
        "ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1",
    ]
    if not prebuilt and plan.language == "python":
        lines.append("ENV PIP_NO_CACHE_DIR=1 UV_NO_CACHE=1")
    bootstrap = (
        "if ! command -v python >/dev/null 2>&1; then "
        "if command -v python3 >/dev/null 2>&1; then "
        'ln -sf "$(command -v python3)" /usr/local/bin/python; '
        "elif command -v apt-get >/dev/null 2>&1; then apt-get update && "
        "apt-get install -y python3 python3-venv && "
        "ln -s /usr/bin/python3 /usr/local/bin/python; "
        "elif command -v apk >/dev/null 2>&1; then apk add --no-cache python3 py3-pip; "
        "ln -s /usr/bin/python3 /usr/local/bin/python; "
        "else echo 'No supported Python launcher in base image' >&2; exit 120; fi; fi"
    )
    lines.append("RUN " + json.dumps(["sh", "-c", bootstrap]))
    if plan.system_packages:
        lines.append(
            "RUN "
            + json.dumps(
                [
                    "sh",
                    "-c",
                    "apt-get update && apt-get install -y --no-install-recommends "
                    + " ".join(plan.system_packages)
                    + " && rm -rf /var/lib/apt/lists/*",
                ]
            )
        )
    lines += ["COPY container_entry.py container_setup.py environment.json /opt/repoharness/"]
    if prebuilt and plan.language == "python" and plan.repair_packages:
        # 只在构建阶段补齐诊断出的依赖，使用与任务执行一致的 Python 环境。
        lines.append("RUN " + json.dumps(["python", "-I", "/opt/repoharness/container_setup.py"]))
    if not prebuilt:
        lines += [
            "COPY dependencies/ /opt/dependency-source/",
            "COPY source/ /opt/source/",
        ]
        lines.append("WORKDIR /opt/dependency-source/" + plan.project_root)
        if plan.language == "go":
            lines.append("ENV GOMODCACHE=/opt/go/pkg/mod")
        elif plan.language == "rust":
            lines.append("ENV CARGO_HOME=/opt/cargo")
        elif plan.language == "dotnet":
            lines.append("ENV NUGET_PACKAGES=/opt/nuget")
        for command in plan.install_commands:
            if not command or any(not isinstance(item, str) or "\x00" in item for item in command):
                raise EnvironmentError("invalid_install_command", "安装命令必须是非空参数数组")
            lines.append("RUN " + json.dumps(command, ensure_ascii=False))
        # Node/PHP 在依赖快照安装后的缓存固定保留，运行时连接到当前任务副本。
        if plan.language in {"node", "php"}:
            name = "node_modules" if plan.language == "node" else "vendor"
            lines.append(
                "RUN "
                + json.dumps(
                    [
                        "sh",
                        "-c",
                        f"if [ -d {name} ]; then cp -a {name} /opt/source/{name}; fi",
                    ]
                )
            )
        elif plan.language in {"maven", "gradle"}:
            cache = ".m2" if plan.language == "maven" else ".gradle"
            target = "m2" if plan.language == "maven" else "gradle"
            lines.append(
                "RUN "
                + json.dumps(
                    [
                        "sh",
                        "-c",
                        f"mkdir -p /opt/cache; if [ -d /root/{cache} ]; then "
                        f"cp -a /root/{cache} /opt/cache/{target}; fi",
                    ]
                )
            )
    lines += [
        "WORKDIR /work",
        "USER 65534:65534",
        'ENTRYPOINT ["python", "-I", "/opt/repoharness/container_entry.py"]',
    ]
    return "\n".join(lines) + "\n"
