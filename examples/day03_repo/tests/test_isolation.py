"""在真实容器中检查非 root、只读输入、无密钥和容器临时目录。"""

import os
import socket
import unittest
from pathlib import Path


class IsolationTests(unittest.TestCase):
    """这些断言只有实际进入受限容器后才应通过。"""

    def test_container_marker_and_non_root(self):
        """测试进程收到固定容器标记，并以非 root 用户执行。"""
        self.assertEqual(os.environ.get("REPOHARNESS_TEST_CONTAINER"), "1")
        self.assertEqual(os.getuid(), 65534)

    def test_input_mount_is_read_only(self):
        """原始副本挂载只读，容器只能写入自己的临时副本。"""
        with self.assertRaises(OSError):
            Path("/input/calculator.py").write_text("overwrite", encoding="utf-8")
        Path("temporary-result.txt").write_text("container-only", encoding="utf-8")
        self.assertTrue(Path("/work/repo/temporary-result.txt").exists())

    def test_root_filesystem_is_read_only(self):
        """即使文件权限允许，根文件系统也不能被测试改写。"""
        with self.assertRaises(OSError):
            Path("/opt/repoharness/extra.txt").write_text("not-allowed", encoding="utf-8")

    def test_no_host_keys_or_docker_socket(self):
        """输入不含 .env，环境中没有宿主模型密钥，也没有 Docker 控制 socket。"""
        self.assertFalse(Path("/input/.env").exists())
        self.assertFalse(Path("/var/run/docker.sock").exists())
        for key in ("REPOHARNESS_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
            self.assertNotIn(key, os.environ)

    def test_external_network_is_unreachable(self):
        """尝试访问外部地址必须失败；不依赖 DNS 或真实服务器响应。"""
        with self.assertRaises(OSError):
            socket.create_connection(("198.51.100.1", 443), timeout=1)


if __name__ == "__main__":
    unittest.main()
