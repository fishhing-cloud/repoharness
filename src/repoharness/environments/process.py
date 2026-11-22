"""有界保存 Docker 准备日志，不通过宿主 Shell 执行仓库命令。"""

import subprocess
import threading
from io import BufferedReader
from pathlib import Path
from typing import cast


def run_logged(command: list[str], log: Path, timeout: int) -> tuple[int, str]:
    """持续排空进程输出，最多保存2 MiB；超时或中断终止本次客户端。"""
    process = subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, shell=False
    )
    tail = bytearray()
    written = 0
    failure: list[Exception] = []

    def consume() -> None:
        """日志和内存分别设限，大量构建输出不会占满宿主内存。"""
        nonlocal written
        try:
            with log.open("wb") as stream:
                assert process.stdout is not None
                pipe = cast(BufferedReader, process.stdout)
                while chunk := pipe.read1(8192):
                    tail.extend(chunk)
                    del tail[:-32000]
                    part = chunk[: max(0, 2 * 1024 * 1024 - written)]
                    stream.write(part)
                    stream.flush()  # 小块输出及时落盘，不等待累计到 8192 字节。
                    written += len(part)
        except Exception as error:
            failure.append(error)

    reader = threading.Thread(target=consume, daemon=True)
    reader.start()
    try:
        process.wait(timeout=timeout)
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        process.kill()
        process.wait(timeout=15)
        raise
    finally:
        reader.join(timeout=15)
        if process.stdout:
            process.stdout.close()
    if failure:
        raise failure[0]
    return process.returncode, tail.decode("utf-8", errors="replace")
