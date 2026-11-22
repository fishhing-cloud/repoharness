"""离线构造最小 Git 对象和 MCP 任务数据，不运行 git add/commit 或修改用户仓库。"""

import hashlib
import json
import shutil
import zlib
from pathlib import Path

from repoharness.integrations.github.schemas import GitHubSettings, GitHubTarget
from repoharness.repositories.git import GitRepository
from repoharness.settings import Settings


def object_id(objects: Path, kind: str, content: bytes) -> str:
    """生成实际可由 Git 读取的测试对象，以文件输入替代暂存和提交命令。"""
    raw = f"{kind} {len(content)}\0".encode() + content
    sha = hashlib.sha1(raw).hexdigest()
    path = objects / sha[:2] / sha[2:]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(zlib.compress(raw))
    return sha


def history(tmp_path):
    """创建共同祖先、base 独有修改和 fork head，便于核验 merge-base 语义。"""
    objects = tmp_path / "objects"
    objects.mkdir()

    def commit(files, parent=None):
        """以标准 Git tree/commit 字节构造固定测试历史。"""
        entries = b""
        for name, content in sorted(files.items()):
            blob = object_id(objects, "blob", content.encode())
            entries += b"100644 " + name.encode() + b"\0" + bytes.fromhex(blob)
        tree = object_id(objects, "tree", entries)
        text = f"tree {tree}\n" + (f"parent {parent}\n" if parent else "")
        text += "author Fixture <fixture@example.invalid> 1 +0000\n"
        text += "committer Fixture <fixture@example.invalid> 1 +0000\n\nfixture\n"
        return object_id(objects, "commit", text.encode())

    base_files = {"app.py": "def value():\n    return 1\n", "README.md": "fixture\n"}
    ancestor = commit(base_files)
    base = commit(dict(base_files, **{"base_only.py": "BASE_ONLY = True\n"}), ancestor)
    head = commit(dict(base_files, **{"app.py": "def value():\n    return 0\n"}), ancestor)
    return {"objects": objects, "ancestor": ancestor, "base": base, "head": head}


class FakeMCP:
    """只替代网络数据；Git、工具分发、证据和运行时仍使用生产实现。"""

    def __init__(self, graph, kind="pull"):
        """固定公开任务，fork 分支与基仓库不同，不能把 base tip 当成比较起点。"""
        self.graph = graph
        self.kind = kind
        self.calls = []
        self.on_event = None
        self.closed = False

    def call(self, name, arguments):
        """模拟官方结构化信封，记录请求目的地供权限测试断言。"""
        self.calls.append((name, arguments))
        if name == "search_repositories":
            return {"items": [{"full_name": "fixture/project", "private": False}]}
        if arguments["method"] == "get_comments":
            return [{"body": "A public comment."}]
        if name == "issue_read":
            return {
                "issue": {
                    "title": "value should return two",
                    "body": "Change value() to return 2.",
                },
                "method": "get",
            }
        return {
            "pull_request": {
                "title": "Change value",
                "body": "Keep value positive.",
                "base": {"sha": self.graph["base"], "repo": {"full_name": "fixture/project"}},
                "head": {"sha": self.graph["head"], "repo": {"full_name": "someone/fork"}},
            },
            "method": "get",
        }

    def close(self):
        """记录资源释放，模拟客户端的幂等关闭。"""
        self.closed = True


def install_git_network(monkeypatch, graph):
    """仅替换远端获取；实际 checkout/worktree/merge-base/diff 均由本机 Git 执行。"""
    requests = []
    tips = {}

    def fetch(self, url, sha, depth):
        """用 shallow 边界模拟逐步加深，确保深度不足时实际 Git 无法找到共同祖先。"""
        requests.append((url, sha, depth))
        shutil.copytree(graph["objects"], self.root / ".git/objects", dirs_exist_ok=True)
        entry = tips.setdefault(str(self.root), {})
        entry[sha] = depth
        shallow = self.root / ".git/shallow"
        remaining = [value for value, current_depth in entry.items() if current_depth == 1]
        if remaining:
            shallow.write_text("".join(value + "\n" for value in remaining), encoding="ascii")
        else:
            shallow.unlink(missing_ok=True)

    monkeypatch.setattr(GitRepository, "fetch", fetch)
    monkeypatch.setattr(
        GitRepository,
        "remote_commit",
        lambda self, url, ref: (graph["ancestor"], ref or "refs/heads/main"),
    )
    return requests


def settings(tmp_path, kind="pull", *, depth=8):
    """使用假模型凭据但不调用模型服务，GitHub 目标和参数仍由真实 Settings 约束。"""
    target = GitHubTarget.parse(
        f"https://github.com/fixture/project/{'pull' if kind == 'pull' else 'issues'}/1"
    )
    return Settings(
        api_key="offline-model-not-called",
        workspace=tmp_path,
        api_format="openai",
        model="offline",
        base_url="https://example.invalid/v1",
        task_mode=target.mode,
        runs_dir=tmp_path / "runs",
        auto_environment=False,
        github=GitHubSettings(target, token="never-log-this-token", history_depth=depth),
    )


def tool(registry, name, call_id=None, **arguments):
    """通过实际 Registry 执行，调用者不绕过权限或返回值转换。"""
    from repoharness.contracts import ToolCall

    return registry.execute(
        ToolCall(id=call_id or name, name=name, arguments=json.dumps(arguments))
    )
