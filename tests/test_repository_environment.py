"""普通仓库依靠项目文件发现依赖，不要求数据集字段或预制镜像。"""

from repoharness.environments.discovery import discover


def test_requirements_only_project_with_nested_source(tmp_path):
    """没有根目录 Python 文件或 pyproject 时，requirements 仍能识别 Python 项目。"""
    (tmp_path / "requirements.txt").write_text("example-package==1\n")
    (tmp_path / "app").mkdir()
    (tmp_path / "app/main.py").write_text("print('hello')\n")
    plan = discover(tmp_path)
    assert plan.language == "python"
    assert ["python", "-m", "pip", "install", "-r", "requirements.txt"] in plan.install_commands
    assert not plan.install_project


def test_pyproject_with_only_tool_settings_is_not_installed_as_package(tmp_path):
    """工具配置不是项目打包声明，不应盲目执行 pip install 当前目录。"""
    (tmp_path / "pyproject.toml").write_text("[tool.ruff]\nline-length=100\n")
    plan = discover(tmp_path)
    assert plan.language == "python" and not plan.install_project
    assert not any(command[-1] == "." for command in plan.install_commands)
