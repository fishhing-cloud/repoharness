"""离线验证 Review 的真实快照、工具、证据、完成校验与报告，不衡量模型能力。"""

import json
from copy import deepcopy

import pytest

from repoharness.contracts import Message, ModelResponse, RuntimeConfig, ToolCall, ToolResult
from repoharness.execution.config import TaskConfig
from repoharness.permissions.policy import PermissionPolicy
from repoharness.review.schemas import SubmitFindingsArgs
from repoharness.review.session import ReviewSession
from repoharness.review.snapshot import prepare_review
from repoharness.runtime.loop import AgentRuntime
from repoharness.tools.get_review_diff import GetReviewDiffTool
from repoharness.tools.read_review_file import ReadReviewFileTool
from repoharness.tools.registry import ToolRegistry
from repoharness.tools.submit_findings import SubmitFindingsTool
from repoharness.workspaces.copy_workspace import create_workspace
from tests.fakes import ScriptedModel


@pytest.fixture
def review(tmp_path):
    """准备独立临时目录，不把正确补丁或未来历史放进 Agent 工作区。"""
    base, head = tmp_path / "original-base", tmp_path / "original-head"
    old = (
        "from config import RATE\n\n\ndef total(amount):\n    return amount * (100 - RATE) // 100\n"
    )
    for directory, source in (
        (base, old),
        (head, old.replace("amount * (100 - RATE) // 100", "amount - RATE")),
    ):
        directory.mkdir()
        (directory / "checkout.py").write_text(source, encoding="utf-8")
        (directory / "config.py").write_text("RATE = 20\n", encoding="utf-8")
        (directory / ".env").write_text("CANARY=not-agent-input", encoding="utf-8")
    (base / "deleted.py").write_text("old = True\n", encoding="utf-8")
    (head / "added.py").write_text("new = True\n", encoding="utf-8")
    config = tmp_path / "review.json"
    config.write_text(
        json.dumps(
            {
                "title": "重构折扣",
                "description": "保持会员八折行为",
                "base_path": str(base),
                "source_kind": "synthetic",
            }
        ),
        encoding="utf-8",
    )
    workspace = create_workspace(head, tmp_path / "runs")
    return ReviewSession(prepare_review(config, workspace))


@pytest.fixture
def registry(review):
    """将三个真实工具装配到现有权限 Hook 和 Registry。"""
    return ToolRegistry(
        [GetReviewDiffTool(review), ReadReviewFileTool(review), SubmitFindingsTool(review)],
        policy=PermissionPolicy(review.snapshot.head, "review", TaskConfig()),
    )


def invoke(registry, name, **arguments):
    """通过真实工具执行边界取得统一 ToolResult。"""
    return registry.execute(ToolCall(id="test", name=name, arguments=json.dumps(arguments)))


def candidate(registry):
    """先读取 diff 与两侧代码，构造一个引用真实签发证据的候选问题。"""
    assert invoke(registry, "get_review_diff").ok
    assert invoke(registry, "get_review_diff", path="checkout.py").ok
    record = invoke(registry, "read_review_file", path="checkout.py").output
    return {
        "summary": "发现折扣回归",
        "findings": [
            {
                "path": "checkout.py",
                "side": "head",
                "start_line": 5,
                "end_line": 5,
                "severity": "high",
                "title": "把百分比当成金额扣除",
                "description": "RATE 表示百分比，直接减法改变了结算语义。",
                "impact": "会员会被多收费。",
                "suggestion": "恢复百分比计算。",
                "evidence_ids": [record["id"]],
            }
        ],
        "limitations": [],
    }


def submit(registry, payload):
    """保留 payload 的原样结构，以覆盖工具 schema 与业务校验两层。"""
    return invoke(registry, "submit_findings", **payload)


def test_input_is_frozen_and_no_git_metadata_is_copied(review):
    """两侧均是固定副本，原目录后续变化不会替换已审查的代码版本。"""
    snapshot = review.snapshot
    original = snapshot.head_version
    (snapshot.head.source / "checkout.py").write_text("external new source", encoding="utf-8")
    snapshot.assert_unchanged()
    assert snapshot.head_version == original
    assert not (snapshot.head.path / ".env").exists()
    data = json.loads((review.run_dir / "review-input.json").read_text(encoding="utf-8"))
    assert data["input_kind"] == "directory_snapshots"
    assert data["head"]["version"] == snapshot.head.version()
    assert "not-agent-input" not in json.dumps(data)


def test_pending_report_does_not_mean_no_issues(review):
    """尚未提交结果时报告必须标记 pending，不能将空集合解释为已完成审查。"""
    data = json.loads((review.run_dir / "findings.json").read_text(encoding="utf-8"))
    assert data["status"] == "pending"
    assert "尚未收到" in data["summary"]
    assert data["correctness_evaluation"] == "not_performed"


def test_diff_lists_added_deleted_and_modified_files_with_pagination(registry):
    """分页不能丢失新增、删除和修改文件；每个 diff 绑定相同内容版本。"""
    first = invoke(registry, "get_review_diff", limit=1).output
    second = invoke(registry, "get_review_diff", offset=first["next_offset"], limit=50).output
    entries = first["changed_files"] + second["changed_files"]
    assert {entry["status"] for entry in entries} == {"added", "deleted", "modified"}
    assert second["next_offset"] is None
    assert first["base_version"] == second["base_version"]


def test_diff_character_pages_reconstruct_fixed_diff(review, registry):
    """大 diff 的分页结果可以无损拼回固定内容。"""
    parts, offset = [], 0
    while True:
        result = invoke(
            registry, "get_review_diff", path="checkout.py", offset=offset, max_chars=11
        )
        assert result.ok
        data = result.output
        parts.append(data["diff"])
        if data["next_offset"] is None:
            break
        offset = data["next_offset"]
    assert "".join(parts) == review.snapshot.changes["checkout.py"].diff


@pytest.mark.parametrize(
    "side, needle",
    [
        ("base", "amount * (100 - RATE) // 100"),
        ("head", "amount - RATE"),
    ],
)
def test_evidence_binds_exact_side_lines_and_file_version(review, registry, side, needle):
    """同一路径不同版本得到不同代码和证据，重复读取同片段则复用稳定 ID。"""
    first = invoke(registry, "read_review_file", side=side, path="checkout.py", start_line=5)
    second = invoke(registry, "read_review_file", side=side, path="checkout.py", start_line=5)
    assert first.ok and first.output == second.output
    record = first.output
    assert needle in record["quote"]
    assert record["snapshot_version"] == review.snapshot.version(side)
    assert record["start_line"] == record["end_line"] == 5


@pytest.mark.parametrize(
    "arguments, expected",
    [
        ({"path": "../manifest.json"}, "invalid_review_path"),
        ({"path": ".env"}, "permission_denied"),
        ({"path": "checkout.py", "start_line": 500}, "invalid_evidence_range"),
        ({"path": "checkout.py", "start_line": 5, "end_line": 3}, "invalid_evidence_range"),
        ({"path": "checkout.py", "side": "other"}, "invalid_arguments"),
    ],
)
def test_invalid_evidence_requests_are_tool_errors(registry, arguments, expected):
    """路径、行号与侧别错误统一交给模型修正，不终止整个运行时。"""
    result = invoke(registry, "read_review_file", **arguments)
    assert not result.ok and result.error_type == expected


def test_valid_submission_produces_code_evidence_and_markdown(review, registry):
    """有效 finding 必须包含真实代码、行号和哈希；报告不把引用校验当作正确性标签。"""
    result = submit(registry, candidate(registry))
    assert result.ok
    data = json.loads((review.run_dir / "findings.json").read_text(encoding="utf-8"))
    markdown = (review.run_dir / "report.md").read_text(encoding="utf-8")
    assert len(data["findings"]) == 1 and data["status"] == "submitted"
    assert "checkout.py:5-5" in markdown
    assert "return amount - RATE" in markdown
    assert data["evidence"][0]["file_sha256"] in markdown
    assert data["correctness_evaluation"] == "not_performed"
    assert "未运行测试" in markdown


@pytest.mark.parametrize(
    "mutation, expected",
    [
        ("unknown", "unknown_evidence"),
        ("outside_line", "finding_outside_diff"),
        ("outside_file", "finding_outside_diff"),
        ("range", "invalid_arguments"),
        ("duplicate", "duplicate_finding"),
    ],
)
def test_bad_findings_never_become_valid_reports(review, registry, mutation, expected):
    """伪造引用、非变更定位、非法范围和明显重复都必须被拒绝。"""
    payload = candidate(registry)
    finding = payload["findings"][0]
    if mutation == "unknown":
        finding["evidence_ids"] = ["not-issued"]
    elif mutation == "outside_line":
        finding["start_line"] = finding["end_line"] = 1
    elif mutation == "outside_file":
        finding["path"] = "config.py"
    elif mutation == "range":
        finding["end_line"] = 1
    else:
        payload["findings"].append(deepcopy(finding))
    result = submit(registry, payload)
    assert not result.ok and result.error_type == expected
    assert review.submission is None
    assert json.loads((review.run_dir / "findings.json").read_text())["status"] == "pending"


def test_cross_side_evidence_cannot_support_head_location(registry):
    """base 证据不能冒充 head 的实际定位，关联代码可以引用但须另有主定位证据。"""
    payload = candidate(registry)
    record = invoke(registry, "read_review_file", side="base", path="checkout.py").output
    payload["findings"][0]["evidence_ids"] = [record["id"]]
    assert submit(registry, payload).error_type == "evidence_location_mismatch"


@pytest.mark.parametrize("side", ["base", "head"])
def test_snapshot_tampering_invalidates_new_evidence(review, registry, side):
    """副本被外部修改后不再继续发证，旧行号不能用于新内容。"""
    (review.snapshot.workspace(side).path / "checkout.py").write_text("tampered", encoding="utf-8")
    result = invoke(registry, "read_review_file", path="checkout.py", side=side)
    assert result.error_type == "review_snapshot_changed"


def test_no_findings_requires_explicit_submission_and_reports_coverage(review, registry):
    """空 finding 是有效结果，但报告要显示实际读取范围，不能宣称全面证明无缺陷。"""
    assert (
        invoke(registry, "submit_findings", summary="未发现确认问题").error_type
        == "review_not_started"
    )
    invoke(registry, "get_review_diff")
    assert (
        invoke(registry, "submit_findings", summary="未发现确认问题").error_type == "diff_not_read"
    )
    invoke(registry, "get_review_diff", path="checkout.py")
    result = invoke(registry, "submit_findings", summary="未发现确认问题", findings=[])
    assert result.ok
    data = json.loads((review.run_dir / "findings.json").read_text(encoding="utf-8"))
    assert data["findings"] == []
    assert data["diff_paths_read"] == ["checkout.py"]


def test_unchanged_input_allows_empty_review(tmp_path):
    """真正没有变更的两份输入也能生成明确的空审查结果。"""
    source = tmp_path / "source"
    source.mkdir()
    (source / "code.py").write_text("value = 1", encoding="utf-8")
    config = tmp_path / "review.json"
    config.write_text(
        json.dumps(
            {
                "title": "无变更",
                "description": "检查两个相同版本",
                "base_path": str(source),
            }
        ),
        encoding="utf-8",
    )
    session = ReviewSession(prepare_review(config, create_workspace(source, tmp_path / "runs")))
    session.get_diff(None, 0, 20, 1000)
    result = session.submit(SubmitFindingsArgs(summary="没有文件变更"))
    assert result["accepted"] and result["finding_count"] == 0


def test_failed_resubmission_cannot_reuse_previous_success(review, registry):
    """最近提交失败时，不能用之前的有效结果绕过完成检查。"""
    payload = candidate(registry)
    accepted = submit(registry, payload)
    good = ToolCall(id="good", name="submit_findings")
    bad = ToolCall(id="bad", name="submit_findings")
    messages = [
        Message(role="assistant", tool_calls=[good]),
        Message(role="tool", tool_call_id="good", content=accepted),
        Message(role="assistant", tool_calls=[bad]),
        Message(
            role="tool",
            tool_call_id="bad",
            content=ToolResult(ok=False, error_type="unknown_evidence"),
        ),
    ]
    assert review.validate_completion(messages) is not None


def test_plain_final_text_cannot_finish_review_and_corrections_are_bounded(review, registry):
    """三次自由文本完成声明仍不能代替提交，有限修正耗尽后保留失败工件。"""
    model = ScriptedModel([ModelResponse(content="完成了")] * 3)
    runtime = AgentRuntime(
        model,
        registry,
        system_prompt="review",
        completion_validator=review,
        on_run_finished=review.finish,
    )
    result = runtime.run("审查代码")
    assert result.status == "validation_failed" and result.rounds == 3
    assert result.final_text == ""
    data = json.loads((review.run_dir / "findings.json").read_text(encoding="utf-8"))
    assert data["status"] == "validation_failed"
    # 通用 run.json 的保存由公共记录器负责，端到端覆盖见 test_modes_and_artifacts。
    assert (review.run_dir / "report.md").is_file()


def test_completion_corrections_still_obey_global_round_budget(review, registry):
    """完成反馈不会另开无限循环，仍受原模型轮数限制。"""
    runtime = AgentRuntime(
        ScriptedModel([ModelResponse(content="完成")]),
        registry,
        system_prompt="review",
        completion_validator=review,
        config=RuntimeConfig(max_rounds=1),
    )
    assert runtime.run("审查").status == "round_limit"


def test_finish_artifact_failure_is_not_success():
    """结果保存失败需要明确状态，不能给用户一个看似完整的成功任务。"""

    def fail(result):
        """模拟工件目录不可写，避免异常中的宿主详情被回显。"""
        raise OSError("secret-host-detail")

    runtime = AgentRuntime(
        ScriptedModel([ModelResponse(content="完成")]),
        ToolRegistry(),
        system_prompt="s",
        on_run_finished=fail,
    )
    result = runtime.run("执行")
    assert result.status == "artifact_error"
    assert "secret-host-detail" not in result.error


def test_review_tools_are_denied_in_fix_mode(review):
    """审查结果提交不能跨任务模式混用，仍由统一权限入口控制。"""
    registry = ToolRegistry(
        [GetReviewDiffTool(review)],
        policy=PermissionPolicy(review.snapshot.head, "fix", TaskConfig()),
    )
    assert invoke(registry, "get_review_diff").error_type == "permission_denied"


def test_scripted_demo_uses_actual_app_runtime_tools_and_reports(tmp_path, review, monkeypatch):
    """沿用公共装配验证提前结束和错误证据；不依赖已删除的历史 demo 脚本。"""
    from repoharness.settings import Settings
    from repoharness.tasks.runner import build_task_session

    class ReviewModel:
        """固定演示动作，证据 ID 来自真实读取结果，不创建 SDK 或访问网络。"""

        def __init__(self, **kwargs):
            self.step = 0
            self.evidence_id = None

        def complete(self, messages, tools):
            """第一次过早结束，之后故意提交错证据，再按工具反馈修正并完成。"""
            self.step += 1
            if self.step in {1, 7}:
                return ModelResponse(content="审查完成")
            if self.step == 2:
                name, arguments = "get_review_diff", {}
            elif self.step == 3:
                name, arguments = "get_review_diff", {"path": "checkout.py"}
            elif self.step == 4:
                name, arguments = "read_review_file", {"path": "checkout.py"}
            else:
                if self.step == 5:
                    self.evidence_id = next(
                        m.content for m in reversed(messages) if m.role == "tool"
                    ).output["id"]
                name, arguments = (
                    "submit_findings",
                    {
                        "summary": "折扣回归",
                        "findings": [
                            {
                                "path": "checkout.py",
                                "side": "head",
                                "start_line": 5,
                                "end_line": 5,
                                "severity": "high",
                                "title": "固定减法改变百分比折扣",
                                "description": "RATE 是百分比，不能当作固定金额。",
                                "impact": "结算金额错误",
                                "suggestion": "恢复百分比计算",
                                "evidence_ids": ["made-up" if self.step == 5 else self.evidence_id],
                            }
                        ],
                    },
                )
            return ModelResponse(
                tool_calls=[
                    ToolCall(id=f"demo-{self.step}", name=name, arguments=json.dumps(arguments))
                ]
            )

    config = tmp_path / "review-current.json"
    config.write_text(review.snapshot.specification.model_dump_json(), encoding="utf-8")
    monkeypatch.setattr("repoharness.tasks.runner.ModelClient", ReviewModel)
    session = build_task_session(
        Settings(
            api_key="offline",
            api_format="openai",
            model="scripted",
            base_url="https://example.invalid",
            workspace=review.snapshot.head.source,
            task_mode="review",
            review_config_path=config,
            runs_dir=tmp_path / "app-runs",
            auto_environment=False,
        )
    )
    artifact = session.run("审查变更")
    assert artifact.result.status == "completed"
    assert any(
        m.role == "tool" and m.content.error_type == "unknown_evidence"
        for m in artifact.result.messages
    )
    assert any(
        m.role == "user" and "完成校验未通过" in str(m.content) for m in artifact.result.messages
    )
    data = json.loads((artifact.run_dir / "findings.json").read_text(encoding="utf-8"))
    assert data["status"] == "completed" and len(data["findings"]) == 1
    assert data["runtime"]["input_tokens"] is None
    assert "未运行测试" in (artifact.run_dir / "report.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("side, path", [("base", "deleted.py"), ("head", "added.py")])
def test_added_and_deleted_file_findings_use_the_correct_side(registry, side, path):
    """删除文件可以引用 base，新增文件可以引用 head，不能强制都按 head 路径解析。"""
    invoke(registry, "get_review_diff", path=path)
    record = invoke(registry, "read_review_file", side=side, path=path).output
    result = invoke(
        registry,
        "submit_findings",
        summary="定位检查样例",
        findings=[
            {
                "path": path,
                "side": side,
                "start_line": 1,
                "end_line": 1,
                "severity": "low",
                "title": "仅验证定位协议",
                "description": "这条候选只验证引用，不代表真实问题。",
                "impact": "由独立评测判断。",
                "suggestion": "复核变更意图。",
                "evidence_ids": [record["id"]],
            }
        ],
    )
    assert result.ok


def test_cancellation_during_completion_check_saves_interrupted_state(
    review, registry, monkeypatch
):
    """完成校验中的用户取消也应走统一结束回调，保留中断工件。"""

    def interrupted(messages):
        """模拟读取快照哈希时用户取消。"""
        raise KeyboardInterrupt

    monkeypatch.setattr(review, "validate_completion", interrupted)
    runtime = AgentRuntime(
        ScriptedModel([ModelResponse(content="完成")]),
        registry,
        system_prompt="review",
        completion_validator=review,
        on_run_finished=review.finish,
    )
    assert runtime.run("审查").status == "interrupted"
    data = json.loads((review.run_dir / "findings.json").read_text(encoding="utf-8"))
    assert data["status"] == "interrupted"


def test_unicode_separator_inside_a_line_does_not_change_line_numbers(tmp_path):
    """字符串里的 Unicode 分隔符不是 LF 行号，证据应与编辑器和 diff 的普通行一致。"""
    base, head = tmp_path / "base", tmp_path / "head"
    for directory, value in ((base, 1), (head, 2)):
        directory.mkdir()
        (directory / "code.py").write_text(
            "text = 'x\u2028y'\nvalue = " + str(value) + "\n", encoding="utf-8"
        )
    config = tmp_path / "review.json"
    config.write_text(
        json.dumps(
            {
                "title": "行号",
                "description": "检查值变化",
                "base_path": str(base),
            }
        ),
        encoding="utf-8",
    )
    session = ReviewSession(prepare_review(config, create_workspace(head, tmp_path / "runs")))
    assert session.read_evidence("head", "code.py", 2, 2).quote == "value = 2"
    assert session.snapshot.changes["code.py"].head_lines == {2}
