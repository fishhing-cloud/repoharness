"""测试 MCP 桥接生命周期、只读白名单、响应解包和公开仓库门禁。"""

from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from mcp.types import CallToolResult, TextContent

from repoharness.integrations.github.client import GitHubMCPClient, decode_result
from repoharness.integrations.github.schemas import GitHubSettings, GitHubTarget
from repoharness.integrations.github.source import GitHubSource
from repoharness.tools.base import ToolError


def configuration(token="token-not-logged"):
    """构造固定公开任务，不连接模型服务。"""
    return GitHubSettings(
        GitHubTarget.parse("https://github.com/example/project/issues/3"), token=token
    )


def test_missing_token_fails_before_connection():
    """鉴权配置缺失属于可解释的工具失败，不创建后台线程或访问网络。"""
    client = GitHubMCPClient(configuration(""))
    with pytest.raises(ToolError) as caught:
        client.call("issue_read", {"method": "get"})
    assert caught.value.error_type == "github_auth_required"
    assert client._portal is None
    client.close()


@pytest.mark.parametrize(
    "name,arguments",
    [
        ("issue_write", {"method": "create"}),
        ("pull_request_read", {"method": "merge"}),
        ("git_commit", {}),
        ("issue_read", {"method": "delete"}),
    ],
)
def test_write_tools_rejected_before_network(name, arguments):
    """Token 可用与否不影响应用侧只读边界。"""
    client = GitHubMCPClient(configuration())
    with pytest.raises(ToolError) as caught:
        client.call(name, arguments)
    assert caught.value.error_type == "permission_denied"
    assert client._portal is None
    client.close()


def test_async_bridge_reuses_connection_and_closes(monkeypatch):
    """用 SDK 原生结果对象验证同步/异步桥接，重复调用不重复连接或泄漏后台资源。"""
    events = []

    class Client:
        """仅替代传输端点，保留实际 portal、响应转换及生命周期。"""

        async def list_tools(self):
            """声明官方服务提供的最小只读能力。"""
            return SimpleNamespace(
                tools=[
                    SimpleNamespace(name=name)
                    for name in ("search_repositories", "issue_read", "pull_request_read")
                ]
            )

        async def call_tool(self, name, arguments):
            """返回官方 SDK 类型，参数没有鉴权字段。"""
            events.append((name, arguments))
            return CallToolResult(content=[TextContent(text='{"title":"public"}')])

    @asynccontextmanager
    async def connect(self):
        """连接释放必须在同一个 portal 管理的异步任务中完成。"""
        events.append("connected")
        try:
            yield Client()
        finally:
            events.append("closed")

    monkeypatch.setattr(GitHubMCPClient, "_connect", connect)
    client = GitHubMCPClient(configuration())
    assert client.call("issue_read", {"method": "get"}) == {"title": "public"}
    assert client.call("issue_read", {"method": "get"}) == {"title": "public"}
    client.close()
    client.close()
    assert events.count("connected") == events.count("closed") == 1
    assert "token-not-logged" not in repr(events) + repr(configuration())


def test_remote_error_and_both_output_formats():
    """解析响应只在边界做一次，远程工具错误保持失败。"""
    assert decode_result({"structuredContent": {"items": []}}) == {"items": []}
    assert decode_result({"content": [{"type": "text", "text": "[1,2]"}]}) == [1, 2]
    with pytest.raises(ToolError, match="工具错误"):
        decode_result({"isError": True, "content": []})
    with pytest.raises(ToolError) as caught:
        decode_result({"structuredContent": {"body": "x" * (2 * 1024 * 1024)}})
    assert caught.value.error_type == "mcp_result_too_large"


def test_private_repository_is_not_read():
    """即使鉴权可能有私库权限，本入口也不调用私有 Issue/PR 的读取工具。"""
    calls = []

    class Client:
        """返回私库条目以核验公开属性检查。"""

        def call(self, name, arguments):
            """记录读取门禁前唯一允许发生的公开仓库搜索。"""
            calls.append(name)
            return {"items": [{"full_name": "example/project", "private": True}]}

    source = GitHubSource(configuration(), Client())
    with pytest.raises(ToolError) as caught:
        source.read()
    assert caught.value.error_type == "repository_not_public"
    assert calls == ["search_repositories"]


def test_git_network_uses_system_proxy_without_global_config(tmp_path, monkeypatch):
    """MCP 与 Git 共享可用的系统代理来源，但凭据或代理地址不会作为 Git 参数输出。"""
    from repoharness.repositories.git import GitRepository

    captured = []

    def execute(command, **kwargs):
        """只记录子进程边界，不运行网络或修改全局设置。"""
        captured.append((command, kwargs))
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(
        "repoharness.repositories.git.getproxies", lambda: {"https": "http://127.0.0.1:12345"}
    )
    monkeypatch.setattr("repoharness.repositories.git.proxy_bypass", lambda host: False)
    monkeypatch.setattr("repoharness.repositories.git.subprocess.run", execute)
    git = GitRepository(tmp_path)
    git.run("ls-remote", "--", "https://github.com/example/project.git", "HEAD")
    command, arguments = captured[0]
    assert arguments["env"]["https_proxy"] == "http://127.0.0.1:12345"
    assert arguments["env"]["GIT_CONFIG_GLOBAL"] == __import__("os").devnull
    assert all("12345" not in part for part in command)


def test_annotated_tag_resolves_to_commit_not_tag_object(tmp_path, monkeypatch):
    """Fix 选择附注标签时，应冻结真正提交而不是标签对象 SHA。"""
    from repoharness.repositories.git import GitRepository

    git = GitRepository(tmp_path)
    monkeypatch.setattr(
        git,
        "run",
        lambda *args: ("a" * 40 + "\trefs/tags/v1\n" + "b" * 40 + "\trefs/tags/v1^{}\n").encode(),
    )
    sha, ref = git.remote_commit("https://github.com/example/project.git", "v1")
    assert sha == "b" * 40 and ref == "v1"
