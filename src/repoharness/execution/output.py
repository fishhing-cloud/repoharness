"""有界捕获测试输出，内存保留头尾，同时把原始字节流写入独立日志。"""

from pathlib import Path
from typing import IO, BinaryIO

OUTPUT_BYTES = 64000
MAX_LOG_BYTES = 4 * 1024 * 1024
MAX_RUN_LOG_BYTES = 32 * 1024 * 1024


class OutputCapture:
    """持续排空输出管道；达到磁盘限额后继续排空并明确标记日志不完整。"""

    def __init__(self, log_path: Path | None) -> None:
        """指定日志保存位置；无位置时只做原有的有界内存捕获。"""
        self.log_path = log_path
        self.head = bytearray()
        self.tail = bytearray()
        self.total = 0
        self.saved = 0
        self.log_created = False
        self.error: OSError | ValueError | None = None

    def consume(self, stream: IO[bytes]) -> None:
        """由读取线程调用；日志写入失败也排空管道，避免阻塞容器退出。"""
        log: BinaryIO | None = None
        remaining = 0
        try:
            if self.log_path is not None:
                parent = self.log_path.parent
                if parent.is_symlink() or self.log_path.is_symlink():
                    raise ValueError("测试日志路径不能是符号链接")
                used = 0
                for path in parent.glob("tested-*.log"):
                    if path.is_symlink():
                        raise ValueError("测试日志不能是符号链接")
                    used += path.stat().st_size
                remaining = min(MAX_LOG_BYTES, max(0, MAX_RUN_LOG_BYTES - used))
                log = self.log_path.open("xb")
                self.log_created = True
        except (OSError, ValueError) as error:
            self.error = error
        try:
            while chunk := stream.read(8192):
                self.total += len(chunk)
                if len(self.head) < OUTPUT_BYTES:
                    self.head.extend(chunk[: OUTPUT_BYTES - len(self.head)])
                self.tail.extend(chunk)
                del self.tail[: max(0, len(self.tail) - OUTPUT_BYTES // 2)]
                if log is not None and self.error is None and remaining:
                    try:
                        part = chunk[:remaining]
                        log.write(part)
                        self.saved += len(part)
                        remaining -= len(part)
                    except OSError as error:
                        self.error = error
        except (OSError, ValueError) as error:
            self.error = error
        finally:
            if log is not None:
                try:
                    log.close()
                except OSError as error:
                    self.error = error

    def preview(self) -> str:
        """保持64KB头尾预览规则；磁盘日志另存，不塞入 ToolResult 或会话快照。"""
        output = bytes(self.head)
        if self.total > OUTPUT_BYTES:
            marker = b"\n... [middle output truncated] ...\n"
            output = (
                output[: OUTPUT_BYTES - len(marker) - len(self.tail)]
                + marker
                + bytes(self.tail)
            )
        if output.startswith(b"w\x00s\x00l\x00:"):
            boundary = output.find(b"\n\x00")
            if boundary >= 0:
                output = output[boundary + 2 :]
        return output.decode("utf-8", errors="replace")
