"""校验 GitHub 链接和公开仓库元数据，不执行网络或 Git 操作。"""

import re
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import urlsplit

from repoharness.tools.base import ToolError

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}\Z")
_SHA = re.compile(r"[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?\Z")


@dataclass(frozen=True)
class GitHubTarget:
    """把链接绑定为单一仓库和任务编号，模型不能更换目的地。"""

    owner: str
    repo: str
    number: int
    kind: Literal["issue", "pull"]

    @property
    def mode(self) -> Literal["fix", "review"]:
        """Issue 对应修复，PR 对应审查。"""
        return "fix" if self.kind == "issue" else "review"

    @property
    def url(self) -> str:
        """返回不带查询、凭据或片段的规范链接。"""
        path = "issues" if self.kind == "issue" else "pull"
        return f"https://github.com/{self.owner}/{self.repo}/{path}/{self.number}"

    @classmethod
    def parse(cls, url: str) -> "GitHubTarget":
        """只接受 github.com 的 HTTPS Issue/PR 链接，拒绝任意网络地址。"""
        parsed = urlsplit(url.strip())
        parts = parsed.path.strip("/").split("/")
        if (
            parsed.scheme != "https"
            or parsed.netloc.lower() != "github.com"
            or len(parts) != 4
            or parts[2] not in {"issues", "pull"}
            or not parts[3].isdigit()
            or int(parts[3]) < 1
            or not all(_NAME.fullmatch(value) for value in parts[:2])
        ):
            raise ValueError("请提供 https://github.com/owner/repo/issues/编号 或 /pull/编号。")
        return cls(parts[0], parts[1], int(parts[3]), "issue" if parts[2] == "issues" else "pull")


@dataclass(frozen=True)
class GitHubSettings:
    """GitHub 配置独立于模型服务；凭据不进入 repr、工具参数或运行快照。"""

    target: GitHubTarget
    token: str = field(default="", repr=False)
    endpoint: str = "https://api.githubcopilot.com/mcp/"
    ref: str | None = None
    timeout: float = 120
    history_depth: int = 256

    def __post_init__(self) -> None:
        """限定官方服务地址，避免把 GitHub Token 发往任意 MCP 地址。"""
        if self.endpoint != "https://api.githubcopilot.com/mcp/":
            raise ValueError("GitHub MCP 仅连接官方 https://api.githubcopilot.com/mcp/。")
        if self.timeout <= 0 or not 1 <= self.history_depth <= 4096:
            raise ValueError("GitHub 超时必须为正，历史深度必须在 1–4096 之间。")


def commit_sha(value: object) -> str:
    """Git 对象参数只接受完整 SHA，不接收模型构造的 revision 表达式。"""
    if not isinstance(value, str) or not _SHA.fullmatch(value):
        raise ToolError("invalid_github_metadata", "GitHub 返回了无效的 commit SHA。")
    return value.lower()


def repository_url(full_name: str) -> str:
    """仓库地址由 owner/name 构造，不信任正文或元数据中的任意 clone URL。"""
    parts = full_name.split("/")
    if len(parts) != 2 or not all(_NAME.fullmatch(value) for value in parts):
        raise ToolError("invalid_github_metadata", "GitHub 仓库名称无效。")
    return f"https://github.com/{full_name}.git"


def require_object(value: Any) -> dict[str, Any]:
    """元数据必须是结构化对象，远程自由文本不能直接成为仓库配置。"""
    if not isinstance(value, dict):
        raise ToolError("invalid_github_metadata", "GitHub MCP 未返回有效的 JSON 对象。")
    return value
