"""验证任务副本、最小权限和精确编辑，不依赖 Docker 服务。"""

import json
import os

import pytest

from repoharness.contracts import ToolCall
from repoharness.execution.config import TaskConfig, load_task_config
from repoharness.permissions.policy import PermissionPolicy
from repoharness.tools.base import ToolError
from repoharness.tools.edit_file import EditFileTool
from repoharness.tools.read_file import ReadFileTool
from repoharness.tools.registry import ToolRegistry
from repoharness.workspaces.copy_workspace import build_blob_manifest, create_workspace


@pytest.fixture
def task(tmp_path):
    """构造含生产代码、测试、真实配置和缓存的源目录，并复制到目录外。"""
    source = tmp_path / "original"
    source.mkdir()
    (source / "app.py").write_text("return a * b\n", encoding="utf-8")
    (source / "other.txt").write_text("untouched", encoding="utf-8")
    (source / ".env").write_text("CANARY=secret-value", encoding="utf-8")
    (source / "tests").mkdir()
    (source / "tests/check.py").write_text("assert True", encoding="utf-8")
    (source / ".git").mkdir()
    (source / ".git/config").write_text("private", encoding="utf-8")
    (source / "__pycache__").mkdir()
    (source / "__pycache__/cached.pyc").write_bytes(b"cache")
    return create_workspace(source, tmp_path / "runs")


def policy(task, mode="fix", **config):
    """只为当前测试创建任务策略，不影响实际环境配置。"""
    return PermissionPolicy(task, mode, TaskConfig(**config))


def edit(registry, **arguments):
    """使用真实注册表发起精确编辑，包含执行前后的策略。"""
    return registry.execute(ToolCall(id="edit", name="edit_file", arguments=json.dumps(arguments)))


def test_copy_has_no_secrets_cache_or_git_and_no_shared_file(task):
    """副本排除受保护输入，修改副本不能通过硬链接影响原文件。"""
    for name in (".env", ".git", "__pycache__"):
        assert not (task.path / name).exists()
    assert task.path != task.source
    assert (task.path / "app.py").read_bytes() == (task.source / "app.py").read_bytes()
    (task.path / "app.py").write_text("changed", encoding="utf-8")
    assert "return a * b" in (task.source / "app.py").read_text(encoding="utf-8")
    assert task.original_unchanged()
    assert "secret-value" not in (task.run_dir / "manifest.json").read_text(encoding="utf-8")


def test_source_configuration_is_not_modified(task):
    """排除复制不等于删除，原目录中的配置与 Git 文件必须保留原内容。"""
    assert (task.source / ".env").read_text(encoding="utf-8") == "CANARY=secret-value"
    assert (task.source / ".git/config").read_text(encoding="utf-8") == "private"


def test_each_task_has_an_independent_copy(task):
    """同一原仓库的第二次任务从原始状态开始，不继承前次副本修改。"""
    (task.path / "app.py").write_text("first task", encoding="utf-8")
    second = create_workspace(task.source, task.run_dir.parent)
    assert second.path != task.path
    assert "return a * b" in (second.path / "app.py").read_text(encoding="utf-8")


@pytest.mark.skipif(os.name != "nt", reason="验证 Windows 长路径文件操作")
def test_deep_repository_copy_and_hash_exceed_windows_path_limit(tmp_path):
    """深层测试数据可复制、扫描和核对；普通报告路径不混入 Windows 设备前缀。"""
    source = tmp_path / "source"
    source.mkdir()
    (source / "app.py").write_text("value = 1", encoding="utf-8")
    relative = "data/" + "/".join(["nested" * 3] * 4) + "/sample.dcm"
    data = source / relative
    data.parent.mkdir(parents=True)
    data.write_bytes(b"dicom")
    runs = tmp_path / ("runs-" + "x" * 70)
    task = create_workspace(source, runs)
    assert len(str(task.path / relative)) > 260
    assert not str(task.path).startswith("\\\\?\\")
    assert build_blob_manifest(task.path) == build_blob_manifest(source)
    assert task.original_unchanged()


def test_runs_directory_cannot_be_inside_source(task):
    """拒绝在原仓库中创建任务目录，防止递归复制和原目录污染。"""
    with pytest.raises(ValueError, match="之外"):
        create_workspace(task.source, task.source / "runs")


def test_copy_budget_rejects_oversized_repository(task, monkeypatch):
    """复制上限失败必须报告，不把不完整仓库当作成功副本。"""
    import repoharness.workspaces.copy_workspace as copy_module

    monkeypatch.setattr(copy_module, "MAX_COPY_FILES", 1)
    with pytest.raises(ToolError, match="超过"):
        create_workspace(task.source, task.run_dir.parent)


def test_review_cannot_edit_through_registry(task):
    """Review 的禁止编辑由 Registry 前置 Hook 执行，工具不再依赖权限策略。"""
    registry = ToolRegistry([EditFileTool(task)], policy=policy(task, "review"))
    result = edit(registry, path="app.py", old_text="*", new_text="/")
    assert result.error_type == "permission_denied"
    assert "*" in (task.path / "app.py").read_text(encoding="utf-8")


def test_fix_edit_records_hashes_and_keeps_original(task):
    """编辑返回哈希与版本证据但不自行写事件，写入只发生在副本。"""
    rule = policy(task)
    registry = ToolRegistry([EditFileTool(task)], policy=rule)
    original_version = task.version()
    result = edit(registry, path="app.py", old_text="return a * b", new_text="return a / b")
    assert result.ok
    data = result.output
    assert data["before_blob"] != data["after_blob"]
    assert task.version() != original_version
    assert data["workspace_version"] == task.version()
    assert "return a / b" in (task.path / "app.py").read_text(encoding="utf-8")
    assert "return a * b" in (task.source / "app.py").read_text(encoding="utf-8")
    assert "event" not in data
    assert not (task.run_dir / "events.jsonl").exists()  # 事件统一由公共记录器保存。
    assert task.original_unchanged()


@pytest.mark.parametrize(
    "path", ["tests/check.py", "test_app.py", "task-config.json", "other.txt", "../app.py", ".env"]
)
def test_fix_blocks_tests_configuration_unapproved_files_and_escape(task, path):
    """Fix 也不能修改测试、配置、未授权后缀或副本之外的路径。"""
    rule = policy(task)
    result = edit(
        ToolRegistry([EditFileTool(task)], policy=rule), path=path, old_text="a", new_text="b"
    )
    assert result.error_type == "permission_denied"


def test_absolute_original_path_is_denied(task):
    """原仓库的绝对路径不能穿过副本边界，防止模型绕过相对路径约定。"""
    rule = policy(task)
    result = edit(
        ToolRegistry([EditFileTool(task)], policy=rule),
        path=str(task.source / "app.py"),
        old_text="*",
        new_text="/",
    )
    assert result.error_type == "permission_denied"


@pytest.mark.parametrize(
    "content, old, expected",
    [
        ("abc", "missing", "edit_no_match"),
        ("aaa", "aa", "edit_ambiguous"),
        ("value value", "value", "edit_ambiguous"),
    ],
)
def test_zero_and_multiple_matches_never_write(task, content, old, expected):
    """包括重叠匹配在内，所有不唯一替换都必须拒绝且不写文件。"""
    (task.path / "app.py").write_bytes(content.encode())
    rule = policy(task)
    result = edit(
        ToolRegistry([EditFileTool(task)], policy=rule),
        path="app.py",
        old_text=old,
        new_text="new",
    )
    assert result.error_type == expected
    assert (task.path / "app.py").read_bytes() == content.encode()


def test_bom_and_crlf_survive_exact_edit(task):
    """编辑不能悄悄删除 UTF-8 BOM 或把 CRLF 改为 LF。"""
    (task.path / "app.py").write_bytes(b"\xef\xbb\xbfvalue = 1\r\n")
    rule = policy(task)
    result = edit(
        ToolRegistry([EditFileTool(task)], policy=rule),
        path="app.py",
        old_text="value = 1",
        new_text="value = 2",
    )
    assert result.ok
    assert (task.path / "app.py").read_bytes() == b"\xef\xbb\xbfvalue = 2\r\n"


def test_empty_old_text_is_rejected_by_schema(task):
    """空旧文本不能变成隐式追加或整文件覆盖。"""
    result = edit(
        ToolRegistry([EditFileTool(task)], policy=policy(task)),
        path="app.py",
        old_text="",
        new_text="x",
    )
    assert result.error_type == "invalid_arguments"


def test_policy_protects_control_directory_from_read_tools(task):
    """只读工具也只看到副本，不可读取宿主保存的可信命令与审计记录。"""
    rule = policy(task)
    registry = ToolRegistry([ReadFileTool(task.path)], policy=rule)
    result = registry.execute(
        ToolCall(id="read", name="read_file", arguments=json.dumps({"path": "../manifest.json"}))
    )
    assert result.error_type == "permission_denied"
    assert not (task.run_dir / "events.jsonl").exists()  # 公共记录由 Runtime 回调负责。


def test_source_version_change_is_detected(task):
    """外部改动原仓库可以被检测，避免继续声明源目录与创建时完全相同。"""
    (task.source / "app.py").write_text("external change", encoding="utf-8")
    assert not task.original_unchanged()


def test_trusted_task_configuration_is_separate_from_model_arguments(tmp_path):
    """可信配置从 JSON 加载，未知字段和空命令不能悄悄启用任意执行。"""
    config = tmp_path / "task.json"
    config.write_text(
        json.dumps({"tests": {"unit": {"argv": ["python", "-m", "unittest"]}}}), encoding="utf-8"
    )
    loaded = load_task_config(config)
    assert loaded.tests["unit"].argv == ("python", "-m", "unittest")
    assert load_task_config(None).tests == {}
    with pytest.raises(ValueError):
        TaskConfig.model_validate({"tests": {"unit": {"argv": []}}})
    with pytest.raises(ValueError):
        TaskConfig(image="--privileged")


def test_custom_protected_patterns_are_added_to_mandatory_rules(task):
    """用户可追加保护规则，不能通过配置移除对测试的强制保护。"""
    rule = policy(task, protected_patterns=("app.py",))
    result = edit(
        ToolRegistry([EditFileTool(task)], policy=rule),
        path="app.py",
        old_text="*",
        new_text="/",
    )
    assert result.error_type == "permission_denied"


def test_source_scan_failure_does_not_silently_create_empty_task(task, monkeypatch):
    """遍历权限失败必须报告，不能忽略目录并宣称复制完成。"""
    import repoharness.workspaces.copy_workspace as copy_module

    def denied_walk(root, *, followlinks, onerror):
        """触发真实代码传给 os.walk 的错误回调。"""
        onerror(PermissionError("denied"))
        return iter(())

    monkeypatch.setattr(copy_module.os, "walk", denied_walk)
    with pytest.raises(ToolError) as failure:
        create_workspace(task.source, task.run_dir.parent)
    assert failure.value.error_type == "workspace_unreadable"


def test_repository_entry_budget_includes_directories(task, monkeypatch):
    """大量目录即使文件很少也会受到扫描预算限制。"""
    import repoharness.workspaces.copy_workspace as copy_module

    monkeypatch.setattr(copy_module, "MAX_COPY_ENTRIES", 1)
    with pytest.raises(ToolError) as failure:
        create_workspace(task.source, task.run_dir.parent)
    assert failure.value.error_type == "workspace_too_large"


def test_concurrent_content_change_is_not_overwritten(task, monkeypatch):
    """删除重复权限检查后，文件在实际写入前变化仍应报错并保留外部内容。"""
    import repoharness.tools.edit_file as edit_module

    original_temporary_file = edit_module.tempfile.NamedTemporaryFile

    def change_after_read(*args, **kwargs):
        """在读取原文后创建临时文件时，模拟另一个执行者修改任务文件。"""
        stream = original_temporary_file(*args, **kwargs)
        (task.path / "app.py").write_text("external change", encoding="utf-8")
        return stream

    monkeypatch.setattr(edit_module.tempfile, "NamedTemporaryFile", change_after_read)
    registry = ToolRegistry([EditFileTool(task)], policy=policy(task))
    result = edit(registry, path="app.py", old_text="*", new_text="/")
    assert result.error_type == "edit_conflict"
    assert (task.path / "app.py").read_text(encoding="utf-8") == "external change"
    assert list(task.path.glob(".repoharness-edit-*")) == []
    assert task.original_unchanged()
