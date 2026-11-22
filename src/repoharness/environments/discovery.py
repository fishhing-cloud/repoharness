"""静态读取常见生态环境文件；仓库的 setup.py、脚本和 Dockerfile不在宿主执行。"""

import ast
import configparser
import json
import re
import tomllib
from pathlib import Path
from typing import Any

from packaging.specifiers import InvalidSpecifier, SpecifierSet

from repoharness.environments.schemas import (
    EnvironmentError,
    EnvironmentHint,
    EnvironmentPlan,
)

MAX_CONFIG = 512000
REQUIREMENTS = (
    "requirements.txt",
    "requirements-dev.txt",
    "requirements-test.txt",
    "requirements_test.txt",
    "requirements/base.txt",
    "requirements/dev.txt",
    "requirements/test.txt",
    "requirements/tests.txt",
)


def read_config(root: Path, name: str) -> str:
    """有界读取仓库内普通配置，拒绝符号链接和越界路径。"""
    path = root / name
    if not path.is_file():
        return ""
    if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
        raise EnvironmentError("invalid_environment_path", f"配置路径不受支持：{name}")
    if path.stat().st_size > MAX_CONFIG:
        raise EnvironmentError("configuration_too_large", f"环境配置超过上限：{name}")
    return path.read_text(encoding="utf-8-sig")


def literal(node: ast.AST, names: dict[str, Any]) -> Any:
    """只求值常量、容器及已有变量；不执行调用、导入、属性访问或推导式。"""
    if isinstance(node, ast.Name):
        return names.get(node.id)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = literal(node.left, names), literal(node.right, names)
        return left + right if isinstance(left, list) and isinstance(right, list) else None
    if isinstance(node, ast.Subscript):
        value, key = literal(node.value, names), literal(node.slice, names)
        return value.get(key) if isinstance(value, dict) else None
    if isinstance(node, (ast.List, ast.Tuple)):
        return [literal(item, names) for item in node.elts]
    if isinstance(node, ast.Dict):
        return {literal(k, names): literal(v, names) for k, v in zip(node.keys, node.values) if k}
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "dict"
        and not node.args
    ):
        # 只读取 dict(key=value) 的语法，不调用仓库里的函数。
        return {item.arg: literal(item.value, names) for item in node.keywords if item.arg}
    if isinstance(node, ast.Constant):
        return node.value
    return None


def setup_metadata(text: str) -> dict[str, Any]:
    """从旧式 setup.py 提取静态元数据；动态表达式留给隔离安装阶段处理。"""
    result: dict[str, Any] = {}
    if not text:
        return result
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return result
    names: dict[str, Any] = {}
    for statement in tree.body:
        if isinstance(statement, ast.Assign) and len(statement.targets) == 1:
            target = statement.targets[0]
            value = literal(statement.value, names)
            if isinstance(target, ast.Name):
                names[target.id] = value
            elif isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name):
                mapping = names.get(target.value.id)
                if isinstance(mapping, dict):
                    mapping[literal(target.slice, names)] = value
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and (
            isinstance(node.func, ast.Name) and node.func.id == "setup"
        ):
            for item in node.keywords:
                value = literal(item.value, names)
                if item.arg:
                    result[item.arg] = value
                elif isinstance(value, dict):
                    # 历史项目常用 setup(**opts)，版本和依赖仍然可以静态提取。
                    result.update(value)
    return result


def python_version(
    root: Path, project: dict[str, Any], setup: dict[str, Any], hint: EnvironmentHint
) -> str:
    """优先显式版本，再结合版本约束和历史测试矩阵选择解释器。"""
    if hint.python_version:
        version = hint.python_version
    else:
        pinned = read_config(root, ".python-version").strip()
        match = re.search(r"\b(3\.\d+)", pinned)
        if match:
            version = match[1]
        else:
            classifiers = setup.get("classifiers") or project.get("classifiers") or []
            declared = [
                int(m[1])
                for item in classifiers
                if isinstance(item, str)
                if (m := re.search(r"Python :: 3\.(\d+)$", item))
            ]
            # 历史项目先选择仍能运行其旧依赖的解释器；约束会在下方再次核验。
            version = (
                "3.9"
                if declared and max(declared) <= 10
                else f"3.{min(max(declared), 12)}"
                if declared
                else "3.12"
            )
    requirement = project.get("requires-python") or setup.get("python_requires") or ""
    try:
        spec = SpecifierSet(requirement)
    except InvalidSpecifier as error:
        raise EnvironmentError("invalid_python_constraint", "Python 版本约束无法解析") from error
    if version not in spec:
        options = [f"3.{minor}" for minor in (13, 12, 11, 10, 9, 8)]
        version = next((candidate for candidate in options if candidate in spec), "")
    if not re.fullmatch(r"3\.\d+(?:\.\d+)?", version):
        raise EnvironmentError("unsupported_python_version", "无法选择兼容的 Python 3 版本")
    return version


def discover(root: Path, hint: EnvironmentHint | None = None) -> EnvironmentPlan:
    """静态扫描一个项目目录，识别它属于哪种语言生态，并据此生成一份"环境构建方案"。"""
    hint = hint or EnvironmentHint()
    root = (root / hint.project_root).resolve()
    if not root.is_dir():
        raise EnvironmentError("missing_project_root", "配置的项目目录不存在")
    evidence: dict[str, Any] = {}
    repository_dockerfile = read_config(root, "Dockerfile")
    if repository_dockerfile:
        evidence["repository_dockerfile"] = "Dockerfile"
    for name in (
        "compose.yaml",
        "compose.yml",
        "docker-compose.yml",
        "docker-compose.yaml",
    ):
        if read_config(root, name):
            evidence["service_configuration"] = name
    pyproject_text = read_config(root, "pyproject.toml")
    setup_text = read_config(root, "setup.py")
    setup_cfg = read_config(root, "setup.cfg")
    primary_manifests = (
        "package.json",
        "go.mod",
        "Cargo.toml",
        "pom.xml",
        "build.gradle",
        "Gemfile",
        "composer.json",
    )
    python_files = (
        any(root.glob("*.py")) or any((root / "src").glob("*/__init__.py"))
    ) and not any((root / name).is_file() for name in primary_manifests)
    requirements_project = any((root / name).is_file() for name in REQUIREMENTS) and not any(
        (root / name).is_file() for name in primary_manifests
    )
    if pyproject_text or setup_text or setup_cfg or python_files or requirements_project:
        parsed = tomllib.loads(pyproject_text) if pyproject_text else {}
        project = parsed.get("project", {})
        setup = setup_metadata(setup_text)
        if setup_cfg:
            parser = configparser.ConfigParser(interpolation=None)
            parser.read_string(setup_cfg)
            if parser.has_option("options", "python_requires"):
                setup.setdefault("python_requires", parser.get("options", "python_requires"))
            if parser.has_section("options.extras_require"):
                setup.setdefault("extras_require", dict(parser.items("options.extras_require")))
        version = python_version(root, project, setup, hint)
        extras = dict(project.get("optional-dependencies", {}))
        extras.update(setup.get("extras_require") or {})
        selected = [key for key in ("tests", "test", "testing", "reco") if key in extras]
        packaged = bool(
            setup_text or setup_cfg or parsed.get("build-system") or parsed.get("project")
        )
        constraints = (
            ["pytest<7", "setuptools<69", "wheel<0.42"]
            if int(version.split(".")[1]) <= 9
            else ["pytest", "setuptools", "wheel"]
        )
        commands = [["python", "-m", "pip", "install", *constraints]]
        build_requirements = parsed.get("build-system", {}).get("requires", [])
        if build_requirements:
            commands.append(["python", "-m", "pip", "install", *build_requirements])
        for name in REQUIREMENTS:
            if read_config(root, name):
                commands.append(["python", "-m", "pip", "install", "-r", name])
        uv_locked = (root / "uv.lock").is_file()
        if packaged and not uv_locked:
            suffix = "[" + ",".join(selected) + "]" if selected else ""
            commands.append(
                ["python", "-m", "pip", "install", "--no-build-isolation", "." + suffix]
            )
        poetry = parsed.get("tool", {}).get("poetry", {})
        if poetry and not parsed.get("project"):
            commands.insert(1, ["python", "-m", "pip", "install", "poetry"])
            commands.append(["poetry", "config", "virtualenvs.create", "false"])
            commands.append(["poetry", "install", "--no-interaction", "--no-root"])
        elif uv_locked:
            # 先安装锁定依赖，再以 --no-deps 安装项目，避免先解析最新依赖又安装一次锁文件。
            commands = [commands[0], ["python", "-m", "pip", "install", "uv"]]
            if build_requirements:
                commands.append(["python", "-m", "pip", "install", *build_requirements])
            export = [
                "uv",
                "export",
                "--frozen",
                "--no-emit-project",
                "--no-dev",
                "--output-file",
                "/tmp/requirements.lock",
            ]
            for extra in selected:
                export.extend(["--extra", extra])
            for group in ("test", "tests", "dev"):
                if group in parsed.get("dependency-groups", {}):
                    export.extend(["--group", group])
            commands.extend(
                [export, ["python", "-m", "pip", "install", "-r", "/tmp/requirements.lock"]]
            )
            if packaged:
                commands.append(
                    ["python", "-m", "pip", "install", "--no-build-isolation", "--no-deps", "."]
                )
            evidence["dependency_strategy"] = "uv_lock_first"
        groups = parsed.get("dependency-groups", {})
        dependencies = [
            item
            for key in ("test", "tests", "dev")
            for item in groups.get(key, [])
            if isinstance(item, str)
        ]
        if dependencies and not uv_locked:
            commands.append(["python", "-m", "pip", "install", *dependencies])
        declared = project.get("dependencies", [])
        heavy = [
            item
            for item in declared
            if isinstance(item, str)
            and any(
                item.lower().startswith(name)
                for name in ("torch", "sentence-transformers", "tensorflow")
            )
        ]
        if heavy:
            evidence["heavy_python_dependencies"] = heavy
        modules: list[str] = []
        for parent in (root / "src", root):
            if parent.is_dir():
                modules.extend(
                    child.name
                    for child in parent.iterdir()
                    if child.is_dir()
                    and (child / "__init__.py").is_file()
                    and child.name not in {"tests", "test", "docs", "examples"}
                )
        evidence.update(
            python_constraint=project.get("requires-python") or setup.get("python_requires"),
            test_extras=selected,
            dynamic_setup=bool(setup_text),
            environment_files=[
                name
                for name in ("pyproject.toml", "setup.py", "setup.cfg", "tox.ini")
                if (root / name).is_file()
            ],
        )
        plan = EnvironmentPlan(
            language="python",
            base_image=f"python:{version}-slim",
            python_version=version,
            install_commands=commands,
            test_command=["python", "-m", "pytest", "-q"],
            collect_command=["python", "-m", "pytest", "--collect-only", "-q"],
            python_paths=["src", "."],
            install_project=packaged,
            package_modules=sorted(set(modules))[:10],
            evidence=evidence,
        )
    elif text := read_config(root, "package.json"):
        package = json.loads(text)
        engine = str(package.get("engines", {}).get("node", "22"))
        match = re.search(r"\d+", engine)
        node = match[0] if match else "22"
        manager = str(package.get("packageManager", "npm")).split("@")[0]
        lock = (root / "package-lock.json").exists()
        if manager in {"yarn", "pnpm"}:
            install = [
                ["corepack", "enable"],
                [manager, "install", "--frozen-lockfile"],
            ]
        else:
            install = [["npm", "ci" if lock else "install", "--no-audit", "--no-fund"]]
        test = [manager, "test"]
        plan = EnvironmentPlan(
            language="node",
            base_image=f"node:{node}-bookworm",
            install_commands=install,
            test_command=test,
            evidence={"package_manager": manager},
        )
        if not package.get("scripts", {}).get("test"):
            plan.unresolved.append("package.json 没有 test script，需要提供测试入口")
    elif text := read_config(root, "go.mod"):
        match = re.search(r"(?m)^go\s+(\d+\.\d+)", text)
        version = match[1] if match else "1.24"
        plan = EnvironmentPlan(
            language="go",
            base_image=f"golang:{version}-bookworm",
            install_commands=[["go", "mod", "download"]],
            test_command=["go", "test", "./..."],
        )
    elif text := read_config(root, "Cargo.toml"):
        cargo = tomllib.loads(text)
        version = str(cargo.get("package", {}).get("rust-version", "1"))
        plan = EnvironmentPlan(
            language="rust",
            base_image=f"rust:{version}-bookworm",
            install_commands=[["cargo", "fetch", "--locked"]]
            if (root / "Cargo.lock").exists()
            else [["cargo", "fetch"]],
            test_command=["cargo", "test", "--offline"],
        )
    elif read_config(root, "pom.xml"):
        plan = EnvironmentPlan(
            language="maven",
            base_image="maven:3.9-eclipse-temurin-17",
            install_commands=[["mvn", "-B", "-DskipTests", "dependency:go-offline"]],
            test_command=["mvn", "-B", "-o", "test"],
        )
    elif read_config(root, "build.gradle") or read_config(root, "build.gradle.kts"):
        plan = EnvironmentPlan(
            language="gradle",
            base_image="gradle:8-jdk17",
            install_commands=[["gradle", "--no-daemon", "dependencies"]],
            test_command=["gradle", "--offline", "--no-daemon", "test"],
        )
    elif any(root.glob("*.csproj")) or any(root.glob("*.sln")):
        plan = EnvironmentPlan(
            language="dotnet",
            base_image="mcr.microsoft.com/dotnet/sdk:8.0",
            install_commands=[["dotnet", "restore"]],
            test_command=["dotnet", "test", "--no-restore"],
        )
    elif read_config(root, "Gemfile"):
        plan = EnvironmentPlan(
            language="ruby",
            base_image="ruby:3.3-bookworm",
            install_commands=[["bundle", "install"]],
            test_command=["bundle", "exec", "rake", "test"],
        )
    elif read_config(root, "composer.json"):
        plan = EnvironmentPlan(
            language="php",
            base_image="composer:2",
            install_commands=[["composer", "install", "--no-interaction"]],
            test_command=["composer", "test"],
        )
    else:
        if (hint.base_image or hint.image or repository_dockerfile) and hint.test_command:
            plan = EnvironmentPlan(
                language="custom",
                base_image=hint.base_image or hint.image or "python:3.12-slim",
                install_commands=hint.install_commands,
                test_command=hint.test_command,
            )
        else:
            raise EnvironmentError(
                "unknown_environment",
                "没有识别到可用的项目清单；可通过环境配置提供基础镜像、安装和测试入口",
            )
    if plan.evidence.get("heavy_python_dependencies"):
        plan.warnings.append(
            "项目声明了大型机器学习依赖，默认索引可能安装 CUDA 包；"
            "保留仓库依赖语义，如仅需 CPU 请提供明确的 CPU 环境配置。"
        )
    plan.project_root = hint.project_root
    plan.evidence.update(evidence)
    if hint.base_image:
        plan.base_image = hint.base_image
    if hint.install_commands:
        plan.install_commands = hint.install_commands
    if hint.test_command:
        plan.test_command = hint.test_command
        plan.unresolved = []
    plan.system_packages = hint.system_packages
    if evidence.get("service_configuration"):
        plan.warnings.append("发现 Compose 服务配置；外部服务尚未就绪时，测试可能无法运行")
    return plan
