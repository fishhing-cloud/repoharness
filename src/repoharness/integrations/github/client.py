"""通过官方 MCP SDK 连接 GitHub Remote Server；同步工具复用一个异步连接。"""

import atexit
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from threading import RLock
from typing import Any

import httpx2
from anyio.from_thread import start_blocking_portal
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client

from repoharness.integrations.github.schemas import GitHubSettings
from repoharness.tools.base import ToolError

READ_METHODS = {
    "search_repositories": None,
    "issue_read": {"get", "get_comments"},
    "pull_request_read": {"get", "get_files", "get_diff", "get_comments", "get_commits"},
}


class GitHubMCPClient:
    """只开放指定只读工具，管理初始化、超时、响应解包和连接释放。"""

    def __init__(self, settings: GitHubSettings) -> None:
        """延迟连接；没有 GitHub 任务时不会发起请求或启动后台线程。"""
        self.settings = settings
        self.on_event: Callable[[str, dict[str, Any]], None] | None = None
        self._lock = RLock()
        self._portal_context: Any = None
        self._connection_context: Any = None
        self._portal: Any = None
        self._client: Client | None = None
        atexit.register(self.close)

    @asynccontextmanager
    async def _connect(self) -> AsyncIterator[Client]:
        """凭据只作为官方服务器请求头发送，不允许跨站重定向。"""
        headers = {
            "Authorization": f"Bearer {self.settings.token}",
            "X-MCP-Readonly": "true",
            "X-MCP-Tools": ",".join(READ_METHODS),
        }
        async with httpx2.AsyncClient(
            headers=headers,
            timeout=self.settings.timeout,
            follow_redirects=False,
        ) as http:
            transport = streamable_http_client(
                self.settings.endpoint,
                http_client=http,
                max_sse_event_size=4 * 1024 * 1024,
            )
            async with Client(transport, read_timeout_seconds=self.settings.timeout) as client:
                yield client

    def _ensure_connected(self) -> None:
        """连接和列工具只做一次；错误不输出凭据或底层请求头。"""
        if self._client is not None:
            return
        if not self.settings.token:
            raise ToolError("github_auth_required", "请在 .env 设置 REPOHARNESS_GITHUB_TOKEN。")
        try:
            self._portal_context = start_blocking_portal()
            self._portal = self._portal_context.__enter__()
            self._connection_context = self._portal.wrap_async_context_manager(self._connect())
            self._client = self._connection_context.__enter__()
            listed = self._portal.call(self._client.list_tools)
            available = {tool.name for tool in listed.tools}
            if not set(READ_METHODS).issubset(available):
                raise ToolError("mcp_missing_tools", "GitHub MCP 缺少所需的公开仓库只读工具。")
        except ToolError:
            self.close()
            raise
        except Exception as error:
            self.close()
            raise ToolError(
                "mcp_connection_error",
                f"GitHub MCP 连接失败（{type(error).__name__}），请检查 Token、网络和权限。",
            ) from None

    def call(self, name: str, arguments: dict[str, Any]) -> Any:
        """调用白名单方法，保留远程结构化内容，异常交给 Registry 统一转换。"""
        if name not in READ_METHODS:
            raise ToolError("permission_denied", "未授权该 GitHub MCP 工具。")
        methods = READ_METHODS[name]
        if methods is not None and arguments.get("method") not in methods:
            raise ToolError("permission_denied", "只允许 GitHub MCP 的选定读取方法。")
        with self._lock:
            self._ensure_connected()
            assert self._client is not None
            if self.on_event:
                self.on_event("mcp_request_started", {"server": "github", "tool": name})
            succeeded = False
            try:
                result = self._portal.call(self._client.call_tool, name, arguments)
                raw = result.model_dump(mode="json", by_alias=True, exclude_none=True)
                value = decode_result(raw)
                succeeded = True
            except ToolError:
                raise
            except Exception as error:
                self.close()
                raise ToolError(
                    "mcp_request_error",
                    f"GitHub MCP 请求失败（{type(error).__name__}），可重试当前读取。",
                ) from None
            finally:
                if self.on_event:
                    self.on_event(
                        "mcp_request_finished",
                        {
                            "server": "github",
                            "tool": name,
                            "ok": succeeded,
                        },
                    )
            return value

    def close(self) -> None:
        """显式关闭连接与后台线程，多次调用不会重复释放资源。"""
        with self._lock:
            for context in (self._connection_context, self._portal_context):
                if context is not None:
                    try:
                        context.__exit__(None, None, None)
                    except Exception:
                        pass
            self._client = self._portal = None
            self._connection_context = self._portal_context = None


def decode_result(raw: dict[str, Any]) -> Any:
    """优先使用 structuredContent，否则解析 JSON 文本；不把 JSON 再嵌成转义字符串。"""
    if raw.get("isError") or raw.get("is_error"):
        raise ToolError("mcp_tool_error", "GitHub MCP 返回工具错误，请检查仓库、编号或访问权限。")
    structured = raw.get("structuredContent", raw.get("structured_content"))
    if structured is not None:
        if len(json.dumps(structured, ensure_ascii=False).encode("utf-8")) > 2 * 1024 * 1024:
            raise ToolError("mcp_result_too_large", "GitHub 响应超过 2 MiB，请缩小读取页数。")
        return structured
    texts = [
        item["text"]
        for item in raw.get("content", [])
        if item.get("type") == "text" and isinstance(item.get("text"), str)
    ]
    text = "\n".join(texts)
    if len(text.encode("utf-8")) > 2 * 1024 * 1024:
        raise ToolError("mcp_result_too_large", "GitHub 响应超过 2 MiB，请缩小读取页数。")
    try:
        return json.loads(text)
    except ValueError:
        return text
