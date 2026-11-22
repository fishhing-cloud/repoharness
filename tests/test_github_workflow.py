"""验证 GitHub 任务准备、浅历史、lazy diff、代码版本与权限，不读取评测标签。"""

import json

import pytest

from repoharness.contracts import Message, ToolCall, ToolResult
from repoharness.integrations.github.schemas import GitHubTarget
from repoharness.review.schemas import SubmitFindingsArgs
from repoharness.tasks.runner import build_task_session
from repoharness.tools.base import ToolError
from tests.github_fixtures import FakeMCP, history, install_git_network, settings, tool


@pytest.fixture
def github_session(tmp_path, monkeypatch):
    """准备离线 MCP 与实际 Git 后端，测试结束释放客户端。"""
    graph = history(tmp_path)
    network = install_git_network(monkeypatch, graph)
    clients = []

    def build(kind="pull", depth=8, config=None):
        """允许相同固定历史分别用于 Fix、Review 和深度上限测试。"""
        client = FakeMCP(graph, kind)
        monkeypatch.setattr(
            "repoharness.tasks.github.GitHubMCPClient", lambda configuration: client
        )
        session = build_task_session(settings(tmp_path, kind, depth=depth), execution_config=config)
        clients.append(session)
        return session, graph, network, client

    yield build
    for session in clients:
        session.close()


@pytest.mark.parametrize(
    "url",
    [
        "http://github.com/o/r/issues/1",
        "https://github.com.evil/o/r/pull/1",
        "https://user:secret@github.com/o/r/pull/1",
        "https://github.com/o/r/issues/0",
        "https://github.com/o/r/pull/1/extra",
        "https://github.com/o/r.git/../../x",
    ],
)
def test_target_rejects_other_destinations(url):
    """用户链接不能成为任意网络目的地或本地路径。"""
    with pytest.raises(ValueError):
        GitHubTarget.parse(url)


def test_startup_is_lazy_and_tools_fixed(github_session):
    """启动不获取 Git 或生成 diff，准备前文件访问被统一前置策略拒绝。"""
    session, _, network, _ = github_session()
    registry = session.runtime.tools
    definitions = registry.definitions()
    assert network == []
    assert not (session.workspace.path / ".git").exists()
    assert tool(registry, "read_file", file_path="app.py").error_type == "repository_not_prepared"
    assert tool(registry, "prepare_repository").ok
    assert registry.definitions() == definitions
    names = [item.name for item in definitions]
    assert names.count("git_diff") == 1
    assert session.task.review.snapshot.change_loader is not None
    assert session.task.review.snapshot.changes == {}
    assert (session.workspace.path / ".git").is_dir()


def test_fork_and_merge_base_are_pinned(github_session):
    """实际比较共同祖先而非目标分支新 tip；不会读取基分支独有文件作为 PR 变更。"""
    session, graph, network, _ = github_session()
    result = tool(session.runtime.tools, "prepare_repository")
    assert result.ok
    assert result.output["base_commit"] == graph["ancestor"]
    assert result.output["target_base_commit"] == graph["base"]
    assert result.output["head_commit"] == graph["head"]
    assert result.output["fetch_depth"] == 8 and result.output["full_history"] is False
    assert any(url == "https://github.com/someone/fork.git" for url, _, _ in network)
    before = list(network)
    assert tool(session.runtime.tools, "prepare_repository").output["reused"] is True
    assert before == network
    scope = tool(session.runtime.tools, "git_diff")
    assert scope.ok
    assert [item["path"] for item in scope.output["changed_files"]] == ["app.py"]
    assert session.task.review.diff_paths_read == set()


def test_history_is_bounded_and_failure_is_structured(github_session):
    """找不到共同祖先时不悄悄 unshallow，也不允许继续读取未完成的副本。"""
    session, _, network, _ = github_session(depth=1)
    result = tool(session.runtime.tools, "prepare_repository")
    assert not result.ok and result.error_type == "history_depth_exceeded"
    assert all(depth == 1 for _, _, depth in network)
    assert tool(session.runtime.tools, "git_diff").error_type == "repository_not_prepared"


def test_git_metadata_ignored_and_not_exposed(github_session):
    """Git 元数据维护不改变代码指纹，普通读、搜、编辑工具仍不能访问 .git。"""
    session, _, _, _ = github_session(kind="issue")
    registry = session.runtime.tools
    assert tool(registry, "prepare_repository").ok
    workspace = session.workspace
    before = workspace.version()
    (workspace.path / ".git/FETCH_HEAD").write_text("metadata changed\n", encoding="ascii")
    assert workspace.version() == before
    assert tool(registry, "read_file", file_path=".git/config").error_type == "permission_denied"
    assert not tool(registry, "edit_file", path=".git/config", old_text="a", new_text="b").ok
    listing = tool(registry, "list_files")
    assert ".git" not in json.dumps(listing.output)
    assert workspace.original_unchanged()
    assert "never-log-this-token" not in (workspace.run_dir / "run-config.json").read_text(
        encoding="utf-8"
    )


def test_fix_commit_and_uncommitted_version_are_different(github_session):
    """修改文件不改变 HEAD，但会改变内容指纹，Git 补丁仍相对最初固定 commit。"""
    session, graph, _, _ = github_session(kind="issue")
    registry = session.runtime.tools
    initial = tool(registry, "prepare_repository").output
    edit = tool(registry, "edit_file", path="app.py", old_text="return 1", new_text="return 2")
    assert edit.ok
    assert edit.output["workspace_version"] != initial["workspace_version"]
    diff = tool(registry, "git_diff")
    assert diff.ok and "+    return 2" in diff.output["diff"]
    assert diff.output["base_version"] == initial["workspace_version"]
    assert diff.output["starting_commit"] == graph["ancestor"]
    assert diff.output["workspace_version"] == session.workspace.version()
    state = session.runtime.completion_validator
    assert state.preparer.git.run("rev-parse", "HEAD").decode().strip() == graph["ancestor"]
    assert session.workspace.original_unchanged()
    assert state.require_fix().validate_completion([]) is not None


def test_cached_diff_is_not_delivered(github_session):
    """后台计算、列范围、甚至取得正文，都不能在模型尚未收到时冒充已读。"""
    session, _, _, _ = github_session()
    registry = session.runtime.tools
    assert tool(registry, "prepare_repository").ok
    scope = tool(registry, "git_diff")
    assert scope.ok
    call = ToolCall(id="page", name="git_diff", arguments='{"path":"app.py"}')
    result = registry.execute(call)
    state = session.runtime.completion_validator
    state.observe(call, result)
    assert state.require_review().diff_paths_read == set()
    messages = [
        Message(role="assistant", tool_calls=[call]),
        Message(role="tool", tool_call_id=call.id, content=result),
    ]
    session.runtime.context.prepare(messages, registry.definitions())
    assert state.require_review().diff_paths_read == set()
    session.runtime.context.observe_usage(None)
    assert state.require_review().diff_paths_read == {"app.py"}


def test_preview_cannot_mark_diff_read(github_session):
    """只有预览或归档指针时，模型没有收到 diff 正文，不能登记为已读。"""
    session, _, _, _ = github_session()
    assert tool(session.runtime.tools, "prepare_repository").ok
    tool(session.runtime.tools, "git_diff")
    state = session.runtime.completion_validator
    call = ToolCall(id="previewed", name="git_diff", arguments='{"path":"app.py"}')
    state.observe(call, session.runtime.tools.execute(call))
    state.delivered(
        [
            Message(
                role="tool",
                tool_call_id=call.id,
                content=ToolResult(ok=True, output={"omitted": True, "path": "app.py"}),
            )
        ]
    )
    assert state.require_review().diff_paths_read == set()


def test_review_rejects_write_and_unseen_diff_submission(github_session):
    """准备 Git 不授予 Review 写权限，最终提交仍需实际接收过对应 diff。"""
    session, _, _, _ = github_session()
    registry = session.runtime.tools
    assert tool(registry, "prepare_repository").ok
    assert (
        tool(registry, "edit_file", path="app.py", old_text="0", new_text="1").error_type
        == "unknown_tool"
    )
    assert tool(registry, "git_diff").ok
    result = tool(registry, "submit_findings", summary="No issues.", findings=[], limitations=[])
    assert not result.ok and result.error_type == "diff_not_read"
    review = session.task.review
    review.delivered("app.py", 0, review.snapshot.changes["app.py"].diff)
    assert review.submit(SubmitFindingsArgs(summary="No confirmed issues.", findings=[]))[
        "accepted"
    ]


def test_github_args_cannot_override_target(github_session):
    """MCP 模型工具不接受任意 owner、repo、URL、路径或凭据参数。"""
    session, _, _, client = github_session()
    result = tool(session.runtime.tools, "github_pr", owner="someone", repo="elsewhere")
    assert not result.ok and result.error_type == "invalid_arguments"
    assert client.calls == []
    assert tool(session.runtime.tools, "github_pr").ok
    assert client.calls[-1][1]["owner"] == "fixture"
    session.close()
    assert client.closed


def test_benchmark_does_not_switch_to_online_input(tmp_path):
    """评测入口显式拒绝 GitHub 在线配置，避免固定数据集被新工作流替换。"""
    with pytest.raises(ValueError, match="评测"):
        build_task_session(settings(tmp_path), origin="benchmark")


def test_review_shared_loop_and_evidence_complete(github_session, monkeypatch):
    """完整 Loop 使用真实 Git、真实证据和提交校验；仅模型输出和远端传输为离线输入。"""
    from repoharness.contracts import ModelResponse

    session, _, _, _ = github_session()
    monkeypatch.setattr(
        "repoharness.review.snapshot.make_change",
        lambda *args: pytest.fail("GitHub Review 应保持固定提交的延迟差异加载，不走目录输入装配"),
    )

    class Model:
        """按真实工具结果组装引用，不能预先编造 evidence ID。"""

        def __init__(self):
            self.round = 0
            self.definitions = None

        def complete(self, messages, tools):
            """模拟五轮交互，并检查准备前后的工具契约完全相同。"""
            if self.definitions is None:
                self.definitions = tools
            assert tools == self.definitions
            self.round += 1
            operations = {
                1: [("github_pr", {}), ("prepare_repository", {})],
                2: [("git_diff", {})],
                3: [("git_diff", {"path": "app.py"}), ("read_review_file", {"path": "app.py"})],
            }
            if self.round == 4:
                evidence = next(
                    m.content.output["id"]
                    for m in reversed(messages)
                    if m.role == "tool"
                    and isinstance(m.content, ToolResult)
                    and isinstance(m.content.output, dict)
                    and "id" in m.content.output
                )
                operations[4] = [
                    (
                        "submit_findings",
                        {
                            "summary": "Value regression.",
                            "findings": [
                                {
                                    "path": "app.py",
                                    "side": "head",
                                    "start_line": 2,
                                    "end_line": 2,
                                    "severity": "high",
                                    "title": "Value must remain positive",
                                    "description": "The change returns zero instead of one.",
                                    "impact": "Callers receive an invalid non-positive value.",
                                    "suggestion": "Return the original positive value.",
                                    "evidence_ids": [evidence],
                                }
                            ],
                            "limitations": [],
                        },
                    )
                ]
            if self.round == 5:
                return ModelResponse(content="Review submitted.")
            return ModelResponse(
                finish_reason="tool_calls",
                tool_calls=[
                    ToolCall(id=f"{self.round}-{n}", name=name, arguments=json.dumps(args))
                    for n, (name, args) in enumerate(operations[self.round])
                ],
            )

    session.runtime.model = Model()
    artifact = session.run("Review this PR.")
    assert artifact.result.status == "completed"
    report = json.loads((artifact.run_dir / "findings.json").read_text(encoding="utf-8"))
    assert len(report["findings"]) == 1
    assert report["task"]["input_kind"] == "git_revisions"
    assert report["task"]["diff_loaded"] is True
    assert session.task.review.diff_paths_read == {"app.py"}
    assert session.task.review.snapshot.head_commit == report["task"]["head"]["commit_sha"]


def test_fix_shared_loop_retests_latest_git_patch(github_session):
    """真实 Git 补丁与工作区版本贯穿旧测试失败、编辑、重测和最终提交链路。"""
    from repoharness.contracts import ModelResponse
    from repoharness.execution.config import TaskConfig, TestEntry
    from repoharness.execution.result import ExecutionResult
    from tests.fakes import ScriptedModel

    config = TaskConfig(tests={"visible": TestEntry(argv=("python", "-m", "pytest"))})
    session, graph, _, _ = github_session(kind="issue", config=config)
    state = session.runtime.completion_validator
    original_callback = state.on_prepared
    versions = []

    class Runner:
        """离线测试入口依据实际文件内容判定，不接 Docker、不宣称真实仓库修复效果。"""

        workspace = session.workspace

        def __init__(self):
            self.config = config

        def execute(self, entry, *, selection=None):
            """结果绑定调用时的真实代码版本，旧代码失败，正确修改后通过。"""
            version = self.workspace.version()
            versions.append(version)
            passed = "return 2" in (self.workspace.path / "app.py").read_text(encoding="utf-8")
            return ExecutionResult(
                entry=entry,
                workspace_version=version,
                selection=selection,
                ok=passed,
                exit_code=0 if passed else 1,
                error_type=None if passed else "tests_failed",
            )

    def prepared(details):
        """保留正常任务装配，仅替换本测试的容器执行边界。"""
        original_callback(details)
        state.runner = Runner()
        state.fix.runner = state.runner

    state.on_prepared = prepared

    def response(index, operations):
        """生成模型的原生工具调用，所有动作仍经过真实 Registry。"""
        return ModelResponse(
            finish_reason="tool_calls",
            tool_calls=[
                ToolCall(id=f"{index}-{n}", name=name, arguments=json.dumps(args))
                for n, (name, args) in enumerate(operations)
            ],
        )

    session.runtime.model = ScriptedModel(
        [
            response(1, [("github_issue", {}), ("prepare_repository", {})]),
            response(2, [("run_tests", {})]),
            response(
                3,
                [("edit_file", {"path": "app.py", "old_text": "return 1", "new_text": "return 2"})],
            ),
            response(4, [("git_diff", {}), ("run_tests", {})]),
            response(
                5, [("submit_fix", {"summary": "Return two.", "changes": ["Updated value."]})]
            ),
            ModelResponse(content="Fix submitted."),
        ]
    )
    artifact = session.run("Fix this issue.")
    assert artifact.result.status == "completed"
    assert len(versions) == 3 and versions[0] != versions[1] == versions[2]
    assert state.fix.snapshot.base_commit == graph["ancestor"]
    assert state.fix.snapshot.base_version == versions[0]
    assert state.fix.verified_version == session.workspace.version()
    assert "+    return 2" in (artifact.run_dir / "patch.diff").read_text(encoding="utf-8")


def test_issue_ref_stays_frozen_after_failed_fetch(github_session, monkeypatch):
    """准备遇到网络错误后重试，不能因为默认分支更新而悄悄更换任务起点。"""
    from repoharness.repositories.git import GitRepository

    session, graph, _, _ = github_session(kind="issue")
    calls = []
    real_fetch = GitRepository.fetch

    def remote(self, url, ref):
        """若错误实现重复解析默认分支，第二次会得到不同提交。"""
        calls.append("resolve")
        return (graph["ancestor"] if len(calls) == 1 else graph["head"], "main")

    def fetch(self, url, sha, depth):
        """第一次模拟网络失败；后续使用真实 Git 对象输入。"""
        if not getattr(self, "_failed_once", False):
            self._failed_once = True
            raise ToolError("git_failed", "Transient network failure.")
        return real_fetch(self, url, sha, depth)

    monkeypatch.setattr(GitRepository, "remote_commit", remote)
    monkeypatch.setattr(GitRepository, "fetch", fetch)
    assert not tool(session.runtime.tools, "prepare_repository").ok
    result = tool(session.runtime.tools, "prepare_repository")
    assert result.ok and result.output["starting_commit"] == graph["ancestor"]
    assert calls == ["resolve"]


def test_archived_diff_page_counts_only_after_delivery(github_session):
    """大 diff 原文归档后，只有回读页真正进入发送视图，才登记该页的文件和范围。"""
    session, _, _, _ = github_session()
    assert tool(session.runtime.tools, "prepare_repository").ok
    state = session.runtime.completion_validator
    context = session.runtime.context
    call = ToolCall(id="archived-diff", name="git_diff", arguments='{"path":"app.py"}')
    result = session.runtime.tools.execute(call)
    state.observe(call, result)
    identifier = context.store.persist(call, result)
    assert state.require_review().diff_paths_read == set()
    reread = ToolCall(
        id="reread",
        name="read_tool_result",
        arguments=json.dumps(
            {
                "result_id": identifier,
                "section": "diff",
                "offset": 5,
                "max_chars": 20,
            }
        ),
    )
    page = session.runtime.tools.execute(reread)
    assert page.ok
    state.observe(reread, page)
    assert state.require_review().diff_paths_read == set()
    state.delivered([Message(role="tool", tool_call_id=reread.id, content=page)])
    assert state.require_review().diff_paths_read == {"app.py"}
    assert state.require_review().delivered_ranges["app.py"] == [(5, 25)]


@pytest.mark.parametrize("kind,mode", [("issues", "fix"), ("pull", "review")])
def test_link_configuration_does_not_require_local_issue_or_review_json(
    tmp_path, monkeypatch, kind, mode
):
    """链接决定任务类型；旧 JSON 配置不参与输入，凭据不会进入可打印设置。"""
    from repoharness.settings import load_settings

    values = {
        "REPOHARNESS_API_KEY": "offline-not-a-real-model-key",
        "REPOHARNESS_MODEL": "offline",
        "REPOHARNESS_BASE_URL": "https://example.invalid/v1",
        "REPOHARNESS_API_FORMAT": "openai",
        "REPOHARNESS_WORKSPACE": str(tmp_path),
        "REPOHARNESS_GITHUB_URL": f"https://github.com/example/project/{kind}/1",
        "REPOHARNESS_GITHUB_TOKEN": "never-print-this-secret",
        "REPOHARNESS_TASK_MODE": "normal",
        "REPOHARNESS_FIX_CONFIG": "not-a-real-file.json",
        "REPOHARNESS_REVIEW_CONFIG": "not-a-real-file.json",
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    config = load_settings(tmp_path)
    assert config.task_mode == mode
    assert config.fix_config_path is None and config.review_config_path is None
    assert config.github.token == "never-print-this-secret"
    assert "never-print-this-secret" not in repr(config)
