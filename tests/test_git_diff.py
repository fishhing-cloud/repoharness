"""验证统一 diff 工具的边界，旧名称不再注册或保留兼容模块。"""

from importlib.util import find_spec

import pytest

from repoharness.contracts import ToolCall
from repoharness.tools.git_diff import GitDiffTool
from repoharness.tools.registry import ToolRegistry
from tests.test_review import registry as registry
from tests.test_review import review as review


@pytest.mark.parametrize("old_name", ["get_review_diff", "get_fix_diff"])
def test_old_diff_modules_and_names_removed(registry, old_name):
    """旧工具既不能被 import，也不能通过工具名绕过统一入口。"""
    assert find_spec("repoharness.tools." + old_name) is None
    result = registry.execute(ToolCall(id="removed", name=old_name))
    assert result.error_type == "unknown_tool"


def test_unified_diff_factory_is_lazy(review):
    """读取工具 schema 不触发仓库准备或会话解析，执行时才获取绑定会话。"""
    resolved = []

    def resolve():
        """记录实际调用次数，返回已有真实 Review 会话。"""
        resolved.append(True)
        return review

    diff = GitDiffTool("review", resolve)
    assert diff.definition.name == "git_diff" and resolved == []
    result = ToolRegistry([diff]).execute(ToolCall(id="scope", name="git_diff"))
    assert result.ok and result.output["changed_files"]
    assert resolved == [True]


def test_mismatched_session_cannot_be_used_for_fix(review):
    """即使装配层传错工厂，Fix diff 也不能返回 Review 的比较范围。"""
    tools = ToolRegistry([GitDiffTool("fix", lambda: review)])
    result = tools.execute(ToolCall(id="wrong-binding", name="git_diff"))
    assert result.error_type == "task_binding_mismatch"
