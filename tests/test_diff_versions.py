"""真实 Git 历史比较、跨侧对象导入与正式 Review 覆盖隔离。"""

from repoharness.context.state import TaskContextState
from repoharness.contracts import Message, ToolCall, ToolResult
from tests.test_fix import call, edit_correctly
from tests.test_fix import case as case
from tests.test_review import review as review


def test_fix_compares_past_versions_without_changing_current_state(case):
    """修改两次后仍可比较前两版，默认比较保持从起点到最新代码。"""
    workspace, _, _, fix, tools = case
    first = workspace.version()
    edit_correctly(tools)
    second = workspace.version()
    tools.execute(call("edit2", "edit_file", path="calc.py", old_text="a + b", new_text="a * b"))
    third = workspace.version()
    result = tools.execute(
        call("diff", "git_diff", from_version=first, to_version=second, path="calc.py")
    )
    assert result.ok and "+    return a + b" in result.output["diff"]
    assert "a * b" not in result.output["diff"]
    assert result.output["from_version"] == first and result.output["to_version"] == second
    assert workspace.version() == third and fix.verified_version is None
    default = tools.execute(call("current", "git_diff"))
    assert default.ok and default.output["comparison_kind"] == "task"
    assert default.output["to_version"] == third
    text, offset = "", 0
    while True:
        page = fix.get_diff(first, second, path="calc.py", offset=offset, max_chars=17)
        text += page["diff"]
        if page["next_offset"] is None:
            break
        offset = page["next_offset"]
    assert text == result.output["diff"]


def test_diff_rejects_half_pair_unknown_blob_and_subtree(case):
    """只允许登记过的根树，不开放任意 revision 表达式或库内其他对象。"""
    workspace, _, _, _, tools = case
    tree = workspace.version()
    for args in (
        {"from_version": tree},
        {"from_version": tree, "to_version": "f" * 40},
        {"from_version": tree, "to_version": workspace.snapshot().blobs["calc.py"]},
    ):
        assert not tools.execute(call("bad", "git_diff", **args)).ok


def test_review_auxiliary_compare_does_not_satisfy_formal_scope(review):
    """两侧在独立对象库时也可比较，但不能因此提交正式 Review。"""
    result = review.get_diff(
        review.snapshot.base_version, review.snapshot.head_version, path="checkout.py"
    )
    assert result["comparison_kind"] == "versions" and result["diff"]
    assert not review.scope_seen and not review.diff_paths_read
    context = TaskContextState("review", {})
    context.observe(
        ToolCall(id="aux", name="git_diff", arguments="{}"), ToolResult(ok=True, output=result)
    )
    assert not context.scope_requested and not context.diff_pages
    assert context.sources.records  # 可登记为材料，不算正式覆盖。
    formal = review.get_diff(path="checkout.py")
    assert formal["comparison_kind"] == "task" and review.scope_seen


def test_github_auxiliary_pages_and_archives_do_not_mark_formal_diff(tmp_path, monkeypatch):
    """GitHub 送达回调不能把辅助正文或其归档回读当作正式 PR diff。"""
    from repoharness.tasks.runner import build_task_session
    from tests.github_fixtures import FakeMCP, history, install_git_network, settings

    graph = history(tmp_path)
    install_git_network(monkeypatch, graph)
    client = FakeMCP(graph)
    monkeypatch.setattr("repoharness.tasks.github.GitHubMCPClient", lambda _: client)
    session = build_task_session(settings(tmp_path))
    try:
        state = session.runtime.completion_validator
        assert session.runtime.tools.execute(call("prep", "prepare_repository")).ok
        review = state.require_review()
        invocation = call(
            "aux",
            "git_diff",
            from_version=review.snapshot.base_version,
            to_version=review.snapshot.head_version,
            path="app.py",
        )
        result = session.runtime.tools.execute(invocation)
        assert result.ok
        state.observe(invocation, result)
        store = session.runtime.context.store
        identifier = store.persist(invocation, result)
        state.delivered([Message(role="tool", tool_call_id="aux", content=result)])
        page_call = call("read", "read_tool_result", result_id=identifier, section="diff")
        page = session.runtime.tools.execute(page_call)
        state.observe(page_call, page)
        state.delivered([Message(role="tool", tool_call_id="read", content=page)])
        assert not review.diff_paths_read and not review.scope_seen
    finally:
        session.close()
