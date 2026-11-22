"""Git Review 的延迟差异后端与已送达范围登记，复用原证据和提交校验。"""

from typing import Any

from repoharness.integrations.github.schemas import commit_sha
from repoharness.repositories.git import GitRepository, changed_lines
from repoharness.review.schemas import ReviewInput
from repoharness.review.session import ReviewSession
from repoharness.review.snapshot import ChangedFile, ReviewSnapshot
from repoharness.tools.workspace import private_name
from repoharness.workspaces.copy_workspace import TaskWorkspace, build_blob_manifest


class GitReviewSession(ReviewSession):
    """后台缓存整个 diff 不登记已读，只有实际进入模型请求的正文才登记覆盖范围。"""

    def __init__(self, snapshot: ReviewSnapshot) -> None:
        """未调用 git_diff 时明确保留 pending 状态。"""
        self.delivered_ranges: dict[str, list[tuple[int, int]]] = {}
        super().__init__(snapshot)

    def _task_diff(
        self, path: str | None, offset: int, limit: int, max_chars: int
    ) -> dict[str, Any]:
        """复用原分页输出，但不把执行工具或填充缓存等同于模型已接收。"""
        previous = set(self.diff_paths_read)
        try:
            data = super()._task_diff(path, offset, limit, max_chars)
            data.update(
                base_commit=self.snapshot.base_commit,
                head_commit=self.snapshot.head_commit,
                version_kind="git_tree",
            )
            if path is not None:
                data["offset"] = offset
            return data
        finally:
            self.diff_paths_read = previous

    def delivered(self, path: str, offset: int, text: str) -> None:
        """登记实际送达的片段，范围仍不代表该文件已完整读完或 finding 成立。"""
        if text and path in self.snapshot.changes:
            self.diff_paths_read.add(path)
            ranges = self.delivered_ranges.setdefault(path, [])
            segment = (offset, offset + len(text))
            if segment not in ranges:
                ranges.append(segment)


def create_git_review(
    workspace: TaskWorkspace,
    git: GitRepository,
    prepared: dict[str, Any],
    metadata: dict[str, Any],
) -> GitReviewSession:
    """固定两侧代码与 SHA，保留内容指纹；初始化阶段不计算 diff。"""
    base_dir = workspace.run_dir / "review-base-workspace"
    manifest = build_blob_manifest(base_dir)
    base = TaskWorkspace(base_dir, base_dir, workspace.run_dir, manifest)
    base_sha = commit_sha(prepared["base_commit"])
    head_sha = commit_sha(prepared["head_commit"])
    specification = ReviewInput(
        title=metadata["title"][:300],
        description=(metadata.get("body") or "PR 未提供正文。")[:12000],
        base_path=str(base_dir),
        base_label=base_sha,
        head_label=head_sha,
        source_url=prepared["source_url"],
    )

    def load_changes() -> dict[str, ChangedFile]:
        """按固定 SHA 解析文件清单和 hunk，供原 finding 校验器检查实际变更行。"""
        changes: dict[str, ChangedFile] = {}
        for status, path in git.changed_paths(base_sha, head_sha):
            kind = {"A": "added", "D": "deleted"}.get(status, "modified")
            change = ChangedFile(path, kind, set(), set(), "")
            if any(private_name(part) for part in path.split("/")):
                change.limitation = "protected_file"
            else:
                change.diff = git.diff(base_sha, head_sha, path)
                change.base_lines, change.head_lines = changed_lines(change.diff)
                if not change.base_lines and not change.head_lines:
                    change.limitation = "binary_or_nontext_change"
            changes[path] = change
        return changes

    snapshot = ReviewSnapshot(
        base,
        workspace,
        specification,
        base.version(),
        workspace.version(),
        {},
        load_changes,
        base_sha,
        head_sha,
    )
    return GitReviewSession(snapshot)
