"""下载固定环境提交；归档和完整性记录留在缓存，不进入 Agent 工作区。"""

import json
import re
import shutil
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from urllib.request import ProxyHandler, Request, build_opener, urlopen

from repoharness.environments.schemas import EnvironmentError, EnvironmentHint
from repoharness.sessions.artifacts import write_json
from repoharness.workspaces.copy_workspace import build_blob_manifest
from repoharness.workspaces.manifest_compat import matches_saved_files


def download_setup(hint: EnvironmentHint, cache: Path) -> Path | None:
    """使用固定 SHA 下载依赖快照，校验归档路径和缓存内容，不运行其中代码。"""
    if not hint.environment_setup_commit:
        return None
    if not hint.repo or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", hint.repo):
        raise EnvironmentError("invalid_repository", "环境提交需要明确的 GitHub owner/repo")
    parent = cache / "setup-sources" / hint.repo.replace("/", "__")
    parent.mkdir(parents=True, exist_ok=True)
    if not parent.resolve().is_relative_to(cache.resolve()):
        raise EnvironmentError("unsafe_cache_path", "环境缓存路径越界")
    destination = parent / hint.environment_setup_commit
    marker = parent / (destination.name + ".complete.json")
    if destination.is_symlink() or marker.is_symlink():
        raise EnvironmentError("unsafe_cache_path", "环境缓存不能是符号链接")
    if destination.is_dir() and marker.is_file():
        expected = json.loads(marker.read_text(encoding="utf-8"))
        if matches_saved_files(destination, expected.get("manifest")):
            return destination
        raise EnvironmentError("setup_cache_changed", "环境源码缓存发生变化，请使用新的缓存目录")
    if destination.exists():
        raise EnvironmentError("incomplete_setup_cache", "环境缓存不完整，请使用新的缓存目录")
    url = f"https://codeload.github.com/{hint.repo}/zip/{hint.environment_setup_commit}"
    request = Request(url, headers={"User-Agent": "RepoHarness-environment-preparation"})
    try:
        response = urlopen(request, timeout=45)
    except OSError:
        try:
            response = build_opener(ProxyHandler({})).open(request, timeout=45)
        except OSError as error:
            raise EnvironmentError(
                "setup_download_failed",
                "固定环境源码下载失败：代理和直连均不可用，请检查网络或稍后重试",
            ) from error
    with tempfile.TemporaryDirectory(prefix="setup-", dir=parent) as temporary:
        folder = Path(temporary)
        archive = folder / "source.zip"
        total = 0
        with response, archive.open("wb") as output:
            while chunk := response.read(1024 * 1024):
                total += len(chunk)
                if total > 128 * 1024 * 1024:
                    raise EnvironmentError("setup_archive_too_large", "环境归档超过128 MiB")
                output.write(chunk)
        extracted = folder / "source"
        extracted.mkdir()
        with zipfile.ZipFile(archive) as source:
            members = source.infolist()
            if len(members) > 30000 or sum(item.file_size for item in members) > 256 * 1024 * 1024:
                raise EnvironmentError("setup_archive_too_large", "环境归档解压超过上限")
            for member in members:
                parts = PurePosixPath(member.filename).parts
                if not parts or parts[0] in {"/", ".."} or ".." in parts or "\\" in member.filename:
                    raise EnvironmentError("unsafe_archive", "环境归档路径越界")
                parts = parts[1:]
                if not parts:
                    continue
                if any(":" in part for part in parts):
                    raise EnvironmentError("unsafe_archive", "环境归档包含非法路径")
                if member.external_attr >> 16 & 0o170000 == 0o120000:
                    continue
                target = extracted.joinpath(*parts)
                if member.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with source.open(member) as incoming, target.open("wb") as outgoing:
                        shutil.copyfileobj(incoming, outgoing)
        manifest = build_blob_manifest(extracted)
        extracted.rename(destination)
        write_json(marker, {"commit": hint.environment_setup_commit, "manifest": manifest})
    return destination
