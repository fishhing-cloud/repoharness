"""网络容错只重试临时故障，不掩盖无权限或错误镜像引用。"""

import json
import subprocess

import pytest

from repoharness.environments.manager import EnvironmentManager
from repoharness.environments.schemas import EnvironmentError, EnvironmentHint
from repoharness.environments.sources import download_setup


class CLI:
    """模拟镜像尚未注册，避免测试访问真实 Docker。"""

    def run(self, args, **kwargs):
        return subprocess.CompletedProcess(args, 1, "", "")


@pytest.mark.parametrize("first", ["tls", "timeout"])
def test_transient_error_retries_and_records_each_attempt(tmp_path, monkeypatch, first):
    """TLS 和客户端超时后重试成功，状态日志保留失败证据和成功结果。"""
    manager = EnvironmentManager(tmp_path, CLI(), timeout=900)
    calls = []

    def command(args, log, timeout):
        calls.append(timeout)
        if len(calls) == 1:
            if first == "timeout":
                raise subprocess.TimeoutExpired(args, timeout)
            return 1, "net/http: TLS handshake timeout"
        return 0, "pulled"

    monkeypatch.setattr(manager, "_command", command)
    record = {"attempts": []}
    report = tmp_path / "environment.json"
    assert manager._pull_image("example/image:v1", tmp_path, record, report)[0] == 0
    assert calls == [300, 300]
    assert [x["ok"] for x in record["attempts"]] == [False, True]
    assert json.loads(report.read_text(encoding="utf8"))["attempts"][0]["status"] == "failed"


def test_network_retries_have_limit_and_missing_image_does_not_retry(tmp_path, monkeypatch):
    """网络不通最多三次；不存在的镜像无需浪费重试预算。"""
    manager = EnvironmentManager(tmp_path, CLI())
    monkeypatch.setattr(manager, "_command", lambda *args: (1, "TLS handshake timeout"))
    record = {"attempts": []}
    manager._pull_image("example/image:v1", tmp_path, record, tmp_path / "report.json")
    assert len(record["attempts"]) == 3
    monkeypatch.setattr(manager, "_command", lambda *args: (1, "manifest unknown"))
    record = {"attempts": []}
    manager._pull_image("example/image:v1", tmp_path, record, tmp_path / "report.json")
    assert len(record["attempts"]) == 1


def test_setup_network_failure_has_specific_category(tmp_path, monkeypatch):
    """代理与直连都失败时，明确记录备用下载故障而不是笼统的准备异常。"""

    def fail(*args, **kwargs):
        raise OSError("unavailable")

    class Opener:
        open = fail

    monkeypatch.setattr("repoharness.environments.sources.urlopen", fail)
    monkeypatch.setattr("repoharness.environments.sources.build_opener", lambda *args: Opener())
    with pytest.raises(EnvironmentError) as caught:
        download_setup(
            EnvironmentHint(repo="owner/repo", environment_setup_commit="a" * 40), tmp_path
        )
    assert caught.value.code == "setup_download_failed"
