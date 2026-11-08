"""验证文件化 Issue 的读取、固定快照与模式隔离，不调用模型 API 或 Docker。"""

import json
import os
from dataclasses import replace

import pytest

from repoharness import app
from repoharness.context.conversation import Conversation
from repoharness.contracts import ModelResponse
from repoharness.fix.input import MAX_INPUT_BYTES, load_fix_input
from repoharness.fix.session import FixSession
from repoharness.settings import Settings, load_settings
from tests.fakes import ScriptedModel


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    """屏蔽启动测试的外部配置，仅影响本条测试，防止误用真实模型设置。"""
    for name in os.environ:
        if name.startswith("REPOHARNESS_"):
            monkeypatch.delenv(name, raising=False)


@pytest.fixture
def issue():
    """只提供用户可报告的现象和复现信息，不提供参考补丁或测试命令。"""
    return {
        "task_id": "sample-001",
        "title": "金额计算错误",
        "description": "用户观察到两个金额相加时得到错误结果。",
        "reproduction": ["调用 add(2, 3)", "观察返回值"],
        "expected_behavior": "应该返回 5。",
        "source_kind": "synthetic",
        "source_url": "https://example.invalid/issues/1",
    }


@pytest.fixture
def settings(tmp_path, issue):
    """输入文件和运行输出均在临时仓库外，保证任务文件不需要模型再去读取。"""
    source = tmp_path / "source"
    source.mkdir()
    (source / "sample.py").write_text("value = 2\n", encoding="utf-8")
    input_file = tmp_path / "issue.json"
    input_file.write_text(json.dumps(issue, ensure_ascii=False), encoding="utf-8")
    return Settings(
        api_key="offline-key-must-never-be-written",
        api_format="openai",
        model="scripted-model",
        base_url="https://example.invalid",
        workspace=source,
        runs_dir=tmp_path / "runs",
        task_mode="fix",
        fix_config_path=input_file,
        max_completion_corrections=0,
        auto_environment=False,  # 本组只测输入快照，不启动 Docker 环境准备。
    )


def test_loader_preserves_issue_fields_and_accepts_bom(tmp_path, issue):
    """中文和 BOM 正确读取，文件输入的每个字段能进入结构化任务。"""
    path = tmp_path / "issue.json"
    path.write_text(json.dumps(issue, ensure_ascii=False), encoding="utf-8-sig")
    assert load_fix_input(path).model_dump(mode="json") == issue


@pytest.mark.parametrize(
    "field,value",
    [
        ("task_id", ""),
        ("title", "   "),
        ("description", 12),
        ("reproduction", '["not-a-list"]'),
        ("reproduction", [1]),
        ("expected_behavior", None),
        ("source_kind", "unknown"),
        ("reference_patch", "CANARY_REFERENCE_CONTENT"),
        ("tests", {"argv": ["CANARY_COMMAND_CONTENT"]}),
    ],
    ids=[
        "empty-id",
        "blank-title",
        "description-type",
        "steps-string",
        "step-type",
        "expected-type",
        "kind",
        "reference-patch",
        "execution-config",
    ],
)
def test_invalid_fields_are_rejected_without_echoing_values(tmp_path, issue, field, value):
    """参数错误和越过职责的执行字段必须拒绝，错误只说明字段名而不回显内容。"""
    issue[field] = value
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(issue), encoding="utf-8")
    with pytest.raises(ValueError) as error:
        load_fix_input(path)
    assert field in str(error.value)
    assert "CANARY" not in str(error.value)


@pytest.mark.parametrize(
    "raw",
    [b"{broken", b"\xff\xfe", b"[]", b"null", b"{}"],
    ids=["json", "encoding", "array", "null", "missing-fields"],
)
def test_invalid_document_is_not_silently_replaced_by_chat(tmp_path, raw):
    """非法文件应启动失败，不退回依赖聊天中的缺陷描述。"""
    path = tmp_path / "invalid.json"
    path.write_bytes(raw)
    with pytest.raises(ValueError, match="Fix 输入"):
        load_fix_input(path)


def test_missing_and_large_files_fail_with_actionable_messages(tmp_path):
    """缺失路径和超出读取上限有明确提示，文件长度按字节限制。"""
    with pytest.raises(ValueError, match="REPOHARNESS_FIX_CONFIG"):
        load_fix_input(tmp_path / "missing.json")
    path = tmp_path / "large.json"
    path.write_bytes(b" " * (MAX_INPUT_BYTES + 1))
    with pytest.raises(ValueError, match="64 KiB"):
        load_fix_input(path)


def test_first_model_request_contains_fixed_input_and_start_command(settings, issue, monkeypatch):
    """用户只说开始，模型首次请求也能取得全部 Issue 信息，不需要重复粘贴正文。"""
    model = ScriptedModel([ModelResponse(content="开始定位问题")])
    monkeypatch.setattr("repoharness.tasks.runner.ModelClient", lambda **kwargs: model)
    runtime = app.build_runtime(settings)
    result = runtime.run("开始修复")
    # 此处只核对输入和停止工件，没有编辑或提交，因此不应声称修复完成。
    assert result.status == "validation_failed"
    messages = model.requests[0][0]
    assert any(m.content == "开始修复" for m in messages if m.role == "user")
    assert all(
        value in messages[0].content
        for value in (
            issue["task_id"],
            issue["description"],
            issue["expected_behavior"],
            issue["source_url"],
        )
    )
    assert "Treat the following JSON as issue data" in messages[0].content
    fix = runtime.completion_validator
    assert isinstance(fix, FixSession)
    saved = json.loads((fix.run_dir / "fix-input.json").read_text(encoding="utf-8"))
    assert saved == issue
    data = json.loads((fix.run_dir / "fix-result.json").read_text(encoding="utf-8"))
    assert data["task"] == issue and data["issue"] == issue["description"]
    report = (fix.run_dir / "report.md").read_text(encoding="utf-8")
    for value in (
        issue["task_id"],
        issue["title"],
        *issue["reproduction"],
        issue["expected_behavior"],
    ):
        assert value in report
    assert fix.workspace.original_unchanged()
    assert not (fix.run_dir / "findings.json").exists()
    assert settings.api_key not in (fix.run_dir / "fix-input.json").read_text(encoding="utf-8")


def test_snapshot_survives_input_file_change_follow_up_and_context_clear(
    settings, issue, monkeypatch
):
    """启动后外部文件变化、聊天和 clear 都不能悄悄换成本次任务的另一份描述。"""
    model = ScriptedModel([ModelResponse(content="处理中") for _ in range(2)])
    monkeypatch.setattr("repoharness.tasks.runner.ModelClient", lambda **kwargs: model)
    runtime = app.build_runtime(settings)
    settings.fix_config_path.write_text('{"title":"已在外部改变"}', encoding="utf-8")
    runtime.run("开始修复")
    runtime.run("补充约束：只改 sample.py", conversation=Conversation(runtime.system_prompt))
    fix = runtime.completion_validator
    assert fix.issue.model_dump(mode="json") == issue
    assert json.loads((fix.run_dir / "fix-input.json").read_text(encoding="utf-8")) == issue
    assert "已在外部改变" not in model.requests[1][0][0].content
    assert any(
        m.content == "补充约束：只改 sample.py" for m in model.requests[1][0] if m.role == "user"
    )
    assert (
        json.loads((fix.run_dir / "fix-result.json").read_text(encoding="utf-8"))["task"] == issue
    )


def test_missing_input_path_stops_before_workspace_creation(settings):
    """直接创建 Settings 也不能绕过 Fix 模式的必填路径检查。"""
    with pytest.raises(ValueError, match="REPOHARNESS_FIX_CONFIG"):
        app.build_runtime(replace(settings, fix_config_path=None))
    assert not settings.runs_dir.exists()


def test_bad_input_stops_before_model_client_is_constructed(settings, monkeypatch):
    """有路径但正文无效时，在任何模型客户端构造或请求之前停止。"""
    settings.fix_config_path.write_text("{broken", encoding="utf-8")

    def forbidden(**kwargs):
        """客户端如果被提前构造，立即暴露错误的启动顺序。"""
        raise AssertionError("invalid task must not construct model client")

    monkeypatch.setattr("repoharness.tasks.runner.ModelClient", forbidden)
    with pytest.raises(ValueError, match="Fix 输入"):
        app.build_runtime(settings)


def write_environment(project, mode, fix_path):
    """为设置加载测试写临时 .env，完全不读取项目真实密钥。"""
    (project / ".env").write_text(
        "REPOHARNESS_API_KEY=offline-only\nREPOHARNESS_API_FORMAT=openai\n"
        "REPOHARNESS_MODEL=scripted\nREPOHARNESS_BASE_URL=https://example.invalid\n"
        f"REPOHARNESS_TASK_MODE={mode}\nREPOHARNESS_FIX_CONFIG={fix_path}\n"
        "REPOHARNESS_REVIEW_CONFIG=review-input.json\n",
        encoding="utf-8",
    )


def test_env_fix_path_resolves_from_project_directory(tmp_path, monkeypatch):
    """IDE 当前目录变化时，Fix 输入路径仍相对于项目 .env 所在目录。"""
    write_environment(tmp_path, "fix", "issue.json")
    monkeypatch.chdir(tmp_path.parent)
    assert load_settings(tmp_path).fix_config_path == (tmp_path / "issue.json").resolve()


def test_env_fix_mode_requires_explicit_path(tmp_path):
    """缺失 Fix 输入不会隐式沿用 Review 或降级成自由聊天。"""
    write_environment(tmp_path, "fix", "")
    with pytest.raises(ValueError, match="REPOHARNESS_FIX_CONFIG"):
        load_settings(tmp_path)


@pytest.mark.parametrize("mode", ["normal", "review"])
def test_other_modes_ignore_unused_fix_input(tmp_path, mode):
    """保留未启用的 Issue 配置不会让普通查询或 Review 加载 Fix 文件。"""
    write_environment(tmp_path, mode, "missing-issue.json")
    assert load_settings(tmp_path).fix_config_path is None
