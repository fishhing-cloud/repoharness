"""把 MCP 读取限制到一个公开 Issue/PR，并缓存本任务固定的元数据。"""

from copy import deepcopy
from typing import Any

from repoharness.integrations.github.client import GitHubMCPClient
from repoharness.integrations.github.schemas import GitHubSettings, require_object
from repoharness.tools.base import ToolError


class GitHubSource:
    """不把 MCP 远端仓库、编号或任意 URL 选择权交给模型。"""

    def __init__(self, settings: GitHubSettings, client: GitHubMCPClient) -> None:
        """保留只读连接，第一次读取前先核验仓库公开可见。"""
        self.settings = settings
        self.client = client
        self.public_checked = False
        self.metadata: dict[str, Any] | None = None

    def verify_public(self) -> None:
        """通过官方搜索工具确认公开属性，Token 即使能访问私库也不能突破任务范围。"""
        if self.public_checked:
            return
        target = self.settings.target
        result = require_object(
            self.client.call(
                "search_repositories",
                {
                    "query": f"repo:{target.owner}/{target.repo} is:public",
                    "perPage": 1,
                    "minimal": False,
                },
            )
        )
        items = result.get("items", result.get("repositories", []))
        expected = f"{target.owner}/{target.repo}".casefold()
        if not isinstance(items, list) or not any(
            isinstance(item, dict)
            and str(item.get("full_name", "")).casefold() == expected
            and (item.get("private") is False or item.get("visibility") == "public")
            for item in items
        ):
            raise ToolError(
                "repository_not_public", "未找到可访问的公开仓库；本入口不接入私有仓库。"
            )
        self.public_checked = True

    def read(self, method: str = "get", *, page: int = 1, per_page: int = 20) -> Any:
        """同一任务的 get 固定首次元数据；评论和文件列表按 MCP 页码读取。"""
        self.verify_public()
        if method == "get" and self.metadata is not None:
            return deepcopy(self.metadata)
        target = self.settings.target
        name = "issue_read" if target.kind == "issue" else "pull_request_read"
        allowed = (
            {"get", "get_comments"}
            if target.kind == "issue"
            else {
                "get",
                "get_comments",
                "get_files",
                "get_commits",
            }
        )
        if method not in allowed:
            raise ToolError("permission_denied", "该读取方法不在当前任务的 MCP 白名单中。")
        arguments: dict[str, Any] = {
            "owner": target.owner,
            "repo": target.repo,
            "method": method,
            "issue_number" if target.kind == "issue" else "pullNumber": target.number,
        }
        if method != "get":
            arguments.update(page=page, perPage=per_page)
        result = self.client.call(name, arguments)
        if method == "get":
            result = require_object(result)
            # 官方远端服务器可能返回带 method 的信封；固定元数据使用内部实际对象。
            envelope = "issue" if target.kind == "issue" else "pull_request"
            if isinstance(result.get(envelope), dict) and "title" not in result:
                result = result[envelope]
            if target.kind == "issue" and result.get("pull_request"):
                raise ToolError("github_target_mismatch", "该编号是 PR，请使用 /pull/ 链接。")
            if not isinstance(result.get("title"), str):
                raise ToolError("invalid_github_metadata", "任务元数据缺少标题。")
            self.metadata = deepcopy(result)
        return result
