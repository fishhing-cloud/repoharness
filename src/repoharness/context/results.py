"""保存本次运行的公开工具原文，仅允许通过登记的 ID 回读。"""

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from repoharness.context.schemas import ContextConfig
from repoharness.contracts import ToolCall, ToolResult
from repoharness.sessions.artifacts import write_json
from repoharness.tools.base import ToolError


def json_text(value: Any) -> str:
    """结构化对象只在存储和计量边界编码，不递归把对象变成 JSON 字符串。"""
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


class ResultStore:
    """原文位于副本之外；索引只包含本次 Agent 已执行工具产生的结果。"""

    def __init__(self, run_dir: Path, config: ContextConfig) -> None:
        """绑定独立运行目录，不扫描工作区、评测目录或其他运行工件。"""
        self.run_dir = run_dir.resolve()
        self.directory = self.run_dir / "tool-results"
        self.config = config
        self.entries: dict[str, dict[str, Any]] = {}
        self.calls: dict[str, str] = {}
        self.used_bytes = 0

    def _safe_file(self, path: Path, parent: Path) -> Path:
        """拒绝目录与文件链接，避免回读 ID 被替换成指向隐藏资料的路径。"""
        if (
            parent.is_symlink()
            or path.is_symlink()
            or path.resolve().parent != parent.resolve()
        ):
            raise ToolError("invalid_result_artifact", "结果工件路径越界或是符号链接。")
        return path

    def persist(self, call: ToolCall, result: ToolResult) -> str:
        """独占保存完整 ToolResult；重复准备同一调用时复用 ID，不覆盖原文。"""
        if call.id in self.calls:
            return self.calls[call.id]
        if self.directory.is_symlink():
            raise ToolError("invalid_result_artifact", "工具结果目录不能是符号链接。")
        self.directory.mkdir(exist_ok=True)
        try:
            arguments = json.loads(call.arguments)
        except ValueError:
            arguments = {"raw_arguments": call.arguments}
        document = {
            "schema_version": 1,
            "tool_call_id": call.id,
            "tool": call.name,
            "arguments": arguments,
            "result": result.model_dump(mode="json"),
        }
        raw = (json_text(document) + "\n").encode("utf-8")
        if len(raw) > self.config.max_result_bytes or (
            self.used_bytes + len(raw) > self.config.max_store_bytes
        ):
            raise ToolError(
                "result_store_limit", "工具原文超过工件存储上限，未生成虚假的完整引用。"
            )
        number = len(self.entries) + 1
        while True:
            result_id = f"tool-result-{number:03d}"
            path = self._safe_file(self.directory / f"{result_id}.json", self.directory)
            try:
                with path.open("xb") as stream:
                    stream.write(raw)
                break
            except FileExistsError:
                number += 1
        entry: dict[str, Any] = {
            "file": path.name,
            "tool": call.name,
            "tool_call_id": call.id,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "bytes": len(raw),
        }
        # 只登记可信测试工具明确返回的、运行目录直属的测试日志。
        payload = result.output
        if call.name == "submit_fix" and isinstance(payload, dict):
            payload = payload.get("test_result", {})
        if call.name in {"run_tests", "submit_fix"} and isinstance(payload, dict):
            value = payload.get("output_log")
            if isinstance(value, str) and value:
                log = Path(value)
                if not re.fullmatch(r"tested-[0-9]+\.log", log.name):
                    raise ToolError("invalid_result_artifact", "测试日志名称不合法。")
                self._safe_file(log, self.run_dir)
                if log.stat().st_size > 4 * 1024 * 1024:
                    raise ToolError("invalid_result_artifact", "测试日志超出保存上限。")
                entry["test_log"] = log.name
                entry["test_log_sha256"] = hashlib.sha256(log.read_bytes()).hexdigest()
                entry["test_log_truncated"] = bool(payload.get("output_log_truncated"))
        self.entries[result_id] = entry
        self.calls[call.id] = result_id
        self.used_bytes += len(raw)
        write_json(self.directory / "index.json", self.entries)
        return result_id

    def _read_checked(self, path: Path, parent: Path, sha256: str, limit: int) -> bytes:
        """有界读取并验证登记时哈希；损坏的工件不能作为先前观察重新进入上下文。"""
        self._safe_file(path, parent)
        with path.open("rb") as stream:
            raw = stream.read(limit + 1)
        if len(raw) > limit or hashlib.sha256(raw).hexdigest() != sha256:
            raise ToolError("invalid_result_artifact", "结果工件已变化或超过大小上限。")
        return raw

    def read(
        self, result_id: str, section: str, offset: int, max_chars: int
    ) -> dict[str, Any]:
        """按字符分页读取公开结果或测试日志，不接受用户提供的磁盘路径。"""
        entry = self.entries.get(result_id)
        if entry is None:
            raise ToolError(
                "unknown_result", "该结果 ID 未在本次运行登记，请使用工具预览中的 ID。"
            )
        raw = self._read_checked(
            self.directory / entry["file"],
            self.directory,
            entry["sha256"],
            self.config.max_result_bytes,
        )
        document = json.loads(raw)
        result = document["result"]
        truncated = False
        if section == "test_log":
            if "test_log" not in entry:
                raise ToolError(
                    "missing_result_section", "该工具结果没有已登记的测试日志。"
                )
            log = self._read_checked(
                self.run_dir / entry["test_log"],
                self.run_dir,
                entry["test_log_sha256"],
                4 * 1024 * 1024,
            )
            text = log.decode("utf-8", errors="replace")
            truncated = entry["test_log_truncated"]
            value: Any = text
        else:
            value = result["output"]
            if section in {"diff", "quote"}:
                if not isinstance(value, dict) or not isinstance(
                    value.get(section), str
                ):
                    raise ToolError(
                        "missing_result_section", "该结果没有对应的代码或diff原文节。"
                    )
                value = value[section]
            text = value if isinstance(value, str) else json_text(value)
        if offset > len(text):
            raise ToolError(
                "invalid_result_offset", "offset 超过结果长度，请使用 next_offset。"
            )
        end = min(len(text), offset + max_chars)
        complete = offset == 0 and end == len(text)
        return {
            "result_id": result_id,
            "tool": entry["tool"],
            "section": section,
            "original_ok": result["ok"],
            "original_error_type": result["error_type"],
            "content": value if complete else text[offset:end],
            "content_format": "json"
            if complete and not isinstance(value, str)
            else "text",
            "offset": offset,
            "next_offset": end if end < len(text) else None,
            "offset_unit": "characters",
            "total_chars": len(text),
            "source_truncated": truncated,
        }
