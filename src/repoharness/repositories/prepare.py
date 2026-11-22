"""根据固定 GitHub 元数据准备浅仓库及比较快照，不触发模型或评测器。"""

from typing import Any

from repoharness.integrations.github.schemas import commit_sha, repository_url, require_object
from repoharness.integrations.github.source import GitHubSource
from repoharness.repositories.git import GitRepository
from repoharness.sessions.artifacts import write_json
from repoharness.tools.base import ToolError
from repoharness.workspaces.copy_workspace import TaskWorkspace, build_blob_manifest


class RepositoryPreparer:
    """Fix 仅拉取起点；Review 有限加深两侧直到找到共同祖先，超过上限明确失败。"""

    def __init__(self, workspace: TaskWorkspace, source: GitHubSource) -> None:
        """绑定专用工作目录，准备完成后重复调用复用同一份工作副本。"""
        self.workspace = workspace
        self.source = source
        self.git = GitRepository(workspace.path, timeout=source.settings.timeout)
        self.prepared: dict[str, Any] | None = None
        self.starting_ref: tuple[str, str] | None = None

    def prepare(self) -> dict[str, Any]:
        """获取固定提交、物化所需快照、记录 SHA 与代码指纹；不会拉取完整分支历史。"""
        if self.prepared is not None:
            return dict(self.prepared, reused=True)
        metadata = require_object(self.source.read())
        target = self.source.settings.target
        url = repository_url(f"{target.owner}/{target.repo}")
        self.git.initialize()
        base_sha: str | None = None
        target_base: str | None = None
        selected_ref: str | None = None
        depth = 1
        if target.kind == "issue":
            if self.starting_ref is None:
                self.starting_ref = self.git.remote_commit(url, self.source.settings.ref)
            head, selected_ref = self.starting_ref
            self.git.fetch(url, head, 1)
        else:
            base = require_object(metadata.get("base"))
            head_info = require_object(metadata.get("head"))
            target_base = commit_sha(base.get("sha"))
            head = commit_sha(head_info.get("sha"))
            base_repo = require_object(base.get("repo"))
            if (
                str(base_repo.get("full_name", "")).casefold()
                != f"{target.owner}/{target.repo}".casefold()
            ):
                raise ToolError("github_target_mismatch", "PR base 仓库与输入链接不一致。")
            head_repo = head_info.get("repo")
            # fork 已删除时 GitHub 基仓库通常仍保留该 PR 的对象；不假设 fork 分支在基仓库中。
            head_url = (
                repository_url(head_repo["full_name"]) if isinstance(head_repo, dict) else url
            )
            maximum = self.source.settings.history_depth
            depths = sorted({1, min(8, maximum), min(32, maximum), min(128, maximum), maximum})
            for depth in depths:
                self.git.fetch(url, target_base, depth)
                try:
                    self.git.fetch(head_url, head, depth)
                except ToolError as error:
                    if head_url == url or error.error_type not in {"git_failed", "git_timeout"}:
                        raise
                    # fork 被删除或暂时不可达时，仅尝试基仓库仍保留的同一 PR 对象。
                    self.git.fetch(url, head, depth)
                    head_url = url
                base_sha = self.git.merge_base(target_base, head)
                if base_sha is not None:
                    break
            if base_sha is None:
                raise ToolError(
                    "history_depth_exceeded",
                    "有限历史中未找到 PR 共同祖先，请提高 REPOHARNESS_GITHUB_HISTORY_DEPTH 后重启；"
                    "不会自动拉完整历史。",
                )
        self.git.checkout(head)
        self.git.materialize(self.workspace.source, head)
        manifest = build_blob_manifest(self.workspace.path)
        if build_blob_manifest(self.workspace.source) != manifest:
            raise ToolError("workspace_changed", "初始工作区与固定提交快照不一致。")
        self.workspace.source_manifest.clear()
        self.workspace.source_manifest.update(manifest)
        if base_sha is not None:
            self.git.materialize(self.workspace.run_dir / "review-base-workspace", base_sha)
        snapshot = self.workspace.snapshot(manifest)
        self.prepared = {
            "prepared": True,
            "reused": False,
            "source_url": target.url,
            "task_mode": target.mode,
            "repository": f"{target.owner}/{target.repo}",
            "starting_commit": head,
            "base_commit": base_sha,
            "head_commit": head,
            "target_base_commit": target_base,
            "selected_ref": selected_ref,
            "fetch_depth": depth,
            "full_history": False,
            "workspace_version": snapshot.tree,
            "version_kind": "git_tree",
            "workspace": str(self.workspace.path),
        }
        write_json(self.workspace.run_dir / "repository.json", self.prepared)
        write_json(
            self.workspace.run_dir / "manifest.json",
            {
                "source": str(self.workspace.source),
                "workspace": str(self.workspace.path),
                "files": manifest,
                "files_integrity_algorithm": "git_blob",
                "version": snapshot.tree,
                "version_kind": "git_tree",
                "starting_commit": head,
            },
        )
        return self.prepared
