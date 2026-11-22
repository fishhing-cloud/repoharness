"""封装任务目录中的必要 Git 操作；不暂存、提交、推送或递归获取完整历史。"""

import json
import os
import re
import subprocess
import tempfile
from collections.abc import Callable
from functools import cache
from pathlib import Path
from typing import Any
from urllib.request import getproxies, proxy_bypass

from repoharness.filesystem import filesystem_path
from repoharness.integrations.github.schemas import commit_sha
from repoharness.tools.base import ToolError

_COMMANDS = {
    "init",
    "fetch",
    "ls-remote",
    "checkout",
    "rev-parse",
    "merge-base",
    "diff",
    "show",
    "worktree",
    "hash-object",
    "mktree",
    "cat-file",
    "pack-objects",
    "unpack-objects",
}


class GitRepository:
    """Git 只能在绑定的任务仓库中运行，参数由程序构造，不接受任意命令字符串。"""

    def __init__(self, root: Path, *, timeout: float = 120) -> None:
        """使用独立新仓库，禁止借用外部 Git 元数据或共享对象替代路径。"""
        self.root = root.resolve()
        self.timeout = timeout
        self.on_event: Callable[[str, dict[str, Any]], None] | None = None

    def run(
        self, *arguments: str, allow_failure: bool = False, stdin: bytes | None = None
    ) -> bytes:
        """隔离全局 Git 配置、凭据助手和钩子，保留二进制输出，超时返回结构化错误。"""
        if not arguments or arguments[0] not in _COMMANDS:
            raise ToolError("permission_denied", "Git 操作不在任务白名单内。")
        if arguments[0] == "worktree" and arguments[1] not in {"add", "list"}:
            raise ToolError("permission_denied", "仅允许创建和查询任务 worktree。")
        root = filesystem_path(self.root)
        metadata = root / ".git"
        if (
            root.is_symlink()
            or root.is_junction()
            or metadata.is_symlink()
            or metadata.is_junction()
            or (metadata.exists() and not metadata.is_dir())
        ):
            raise ToolError("invalid_git_directory", "任务仓库必须使用自身的 .git 目录。")
        if (metadata / "objects/info/alternates").exists():
            raise ToolError("invalid_git_directory", "任务 Git 仓库不能借用外部对象库。")
        environment = {
            key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")
        }
        environment.update(
            {
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_OPTIONAL_LOCKS": "0",
                "GIT_LFS_SKIP_SMUDGE": "1",
            }
        )
        if arguments[0] in {"fetch", "ls-remote"} and not proxy_bypass("github.com"):
            # 与 MCP 的 HTTP 客户端一致，兼容 Windows 系统代理；不改全局 Git 配置。
            proxies = getproxies()
            proxy = proxies.get("https") or proxies.get("all")
            if proxy:
                environment["https_proxy"] = proxy if "://" in proxy else "http://" + proxy
        command = [
            "git",
            "--no-pager",
            "--literal-pathspecs",
            "-c",
            "core.hooksPath=" + os.devnull,
            "-c",
            "core.fsmonitor=false",
            "-c",
            "core.symlinks=false",
            "-c",
            "core.longpaths=true",
            "-c",
            "core.quotepath=false",
            "-c",
            "submodule.recurse=false",
            "-c",
            "diff.submodule=short",
            "-c",
            "credential.helper=",
            "-c",
            "protocol.file.allow=never",
            "-c",
            "protocol.ext.allow=never",
        ]
        if os.name == "nt" and len(str(self.root)) >= 240:
            raise ToolError("git_path_too_long", "Git 仓库根目录过深，请缩短运行目录路径。")
        command.extend(arguments)
        try:
            result = subprocess.run(
                command,
                cwd=self.root,
                env=environment,
                shell=False,
                capture_output=True,
                input=stdin,
                timeout=self.timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise ToolError(
                "git_timeout", f"Git {arguments[0]} 超时，请检查网络或缩小仓库范围。"
            ) from None
        except FileNotFoundError:
            raise ToolError("git_unavailable", "未找到 Git，请安装 Git 并将其加入 PATH。") from None
        if self.on_event:
            self.on_event(
                "git_operation", {"operation": arguments[0], "exit_code": result.returncode}
            )
        if result.returncode and not allow_failure:
            raise ToolError(
                "git_failed", f"Git {arguments[0]} 失败；请确认公开仓库、固定版本和网络可用。"
            )
        return result.stdout if result.returncode == 0 else b""

    def initialize(self) -> None:
        """仅初始化当前任务仓库，空模板避免安装用户钩子。"""
        filesystem_path(self.root).mkdir(parents=True, exist_ok=True)
        self.run("init", "--template=", "--quiet")

    def remote_commit(self, url: str, ref: str | None) -> tuple[str, str]:
        """冻结默认分支或显式 ref；后续只按解析出的 SHA 获取，不随远端分支变化。"""
        selected = ref or "HEAD"
        if (
            selected.startswith("-")
            or not re.fullmatch(r"[A-Za-z0-9._/-]+", selected)
            or ".." in selected
            or "//" in selected
        ):
            raise ToolError("invalid_git_ref", "请使用分支、标签或完整 commit SHA。")
        if re.fullmatch(r"[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?", selected):
            return commit_sha(selected), selected
        output = self.run(
            "ls-remote",
            "--symref",
            "--",
            url,
            selected,
            "refs/heads/" + selected,
            "refs/tags/" + selected,
            selected + "^{}",
            "refs/tags/" + selected + "^{}",
        ).decode("utf-8")
        refs: dict[str, str] = {}
        branch = selected
        for line in output.splitlines():
            value, name = line.split("\t", 1)
            if value.startswith("ref: "):
                branch = value[5:]
            else:
                refs[name] = value
        for name in (selected, "refs/heads/" + selected, "refs/tags/" + selected):
            if name in refs:
                # 附注标签指向 tag 对象，必须冻结其剥离后的 commit，不能把 tag SHA 当成提交。
                return commit_sha(refs.get(name + "^{}", refs[name])), branch
        raise ToolError("git_ref_not_found", "未找到指定分支、标签或默认 HEAD。")

    def fetch(self, url: str, sha: str, depth: int) -> None:
        """只获取固定对象及有限祖先，不获取其他分支、标签或子模块。"""
        self.run(
            "fetch",
            "--quiet",
            "--no-tags",
            "--no-recurse-submodules",
            f"--depth={depth}",
            "--",
            url,
            commit_sha(sha),
        )
        actual = self.run("rev-parse", "--verify", "FETCH_HEAD^{commit}").decode().strip()
        if actual != sha:
            raise ToolError("git_revision_mismatch", "获取的提交与已冻结 SHA 不一致。")

    def checkout(self, sha: str) -> None:
        """仅在新建任务仓库中切换到固定 detached HEAD；不操作原仓库或暂存提交。"""
        self.run("checkout", "--quiet", "--detach", "--no-recurse-submodules", commit_sha(sha))

    def merge_base(self, base: str, head: str) -> str | None:
        """在已获取的有限历史中寻找实际 PR 比较基点。"""
        result = self.run("merge-base", commit_sha(base), commit_sha(head), allow_failure=True)
        return commit_sha(result.decode().strip()) if result else None

    def materialize(self, destination: Path, sha: str) -> None:
        """在同一任务目录内创建固定版本快照，共享必要对象，不复制整个 Git 历史。"""
        destination = destination.resolve()
        if not destination.is_relative_to(self.root.parent) or destination == self.root:
            raise ToolError("permission_denied", "Git 快照只能创建在当前任务目录中。")
        if destination.exists():
            listing = self.run("worktree", "list", "--porcelain").decode("utf-8")
            block = f"worktree {destination.as_posix()}\nHEAD {commit_sha(sha)}\n"
            if block not in listing.replace("\\", "/"):
                raise ToolError("repository_conflict", "快照目录已存在，但不属于当前固定任务。")
            return
        self.run("worktree", "add", "--quiet", "--detach", str(destination), commit_sha(sha))

    def blob(self, sha: str, path: str) -> bytes:
        """读取固定提交中的单个文件；相对路径不能是 Git 元数据或 revision 表达式。"""
        name = git_path(path)
        return self.run("show", f"{commit_sha(sha)}:{name}")

    def hash_files(self, paths: list[Path], *, write: bool = False) -> list[str]:
        """批量调用 Git 生成原始文件的 blob ID；禁用属性过滤和换行转换。"""
        if not paths:
            return []
        quoted = "\n".join(json.dumps(path.as_posix(), ensure_ascii=False) for path in paths)
        arguments = ["hash-object", "--no-filters", "--stdin-paths"]
        if write:
            arguments.append("-w")
        raw = self.run(*arguments, stdin=(quoted + "\n").encode("utf-8"))
        identifiers = [commit_sha(value) for value in raw.decode("ascii").splitlines()]
        if len(identifiers) != len(paths):
            raise ToolError("git_version_failed", "Git 未返回全部文件的 blob ID。")
        return identifiers

    def diff(self, base: str, head: str | None = None, path: str | None = None) -> str:
        """比较固定两侧或当前未提交文件，关闭外部 diff、textconv 与重命名猜测。"""
        arguments = [
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            "--no-color",
            "--unified=3",
            "--src-prefix=a/",
            "--dst-prefix=b/",
            commit_sha(base),
        ]
        if head is not None:
            arguments.append(commit_sha(head))
        arguments.append("--")
        if path is not None:
            arguments.append(git_path(path))
        return self.run(*arguments).decode("utf-8", errors="replace")

    def changed_paths(self, base: str, head: str) -> list[tuple[str, str]]:
        """取得固定 PR 的文件变更清单；使用 NUL 分隔处理空格和 Unicode 路径。"""
        raw = self.run(
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            "--name-status",
            "-z",
            commit_sha(base),
            commit_sha(head),
            "--",
        ).split(b"\0")
        return [
            (raw[index].decode(), git_path(raw[index + 1].decode("utf-8")))
            for index in range(0, len(raw) - 1, 2)
        ]


@cache
def _blob_reader() -> tuple[tempfile.TemporaryDirectory[str], GitRepository]:
    """复用独立的临时 Git 读取器，固定 SHA-1 格式，不加载或写入用户仓库的 .git。"""
    storage = tempfile.TemporaryDirectory(prefix="rh-blob-")
    repository = GitRepository(Path(storage.name))
    repository.run("init", "--object-format=sha1", "--template=", "--quiet")
    return storage, repository


def read_blob_ids(paths: list[Path]) -> list[str]:
    """只读取实际文件字节并返回 Git blob ID；无 Git 历史的目录也适用。"""
    if not paths:
        return []
    _storage, repository = _blob_reader()
    return repository.hash_files(paths)


def git_path(value: str) -> str:
    """Git 文件参数仍限定到仓库相对路径，防止路径越界及元数据文件混入差异结果。"""
    name = value.replace("\\", "/")
    if (
        not name
        or name.startswith(("/", "-"))
        or ":" in name
        or any(part in {"", ".", ".."} for part in name.split("/"))
        or any(part.casefold() == ".git" for part in name.split("/"))
        or any(char in name for char in ("\0", "\n", "\r", "\t"))
    ):
        raise ToolError("invalid_git_path", "Git 文件路径必须位于任务仓库中且不能访问 .git。")
    return name


def changed_lines(diff: str) -> tuple[set[int], set[int]]:
    """解析真实 unified-diff hunk，保留两侧实际增删行供 finding 锚点校验。"""
    before: set[int] = set()
    after: set[int] = set()
    old = new = 0
    active = False
    for line in diff.split("\n"):
        match = re.match(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@", line)
        if match:
            old, new = int(match[1]), int(match[2])
            active = True
        elif active and line.startswith("-"):
            before.add(old)
            old += 1
        elif active and line.startswith("+"):
            after.add(new)
            new += 1
        elif active and line.startswith(" "):
            old += 1
            new += 1
        elif line.startswith("diff --git "):
            active = False
    return before, after
