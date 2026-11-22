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
        if parent.is_symlink() or path.is_symlink() or path.resolve().parent != parent.resolve():
            raise ToolError("invalid_result_artifact", "结果工件路径越界或是符号链接。")
        return path

    def persist(self, call: ToolCall, result: ToolResult) -> str:
        """独占保存完整 ToolResult；重复准备同一调用时复用 ID，不覆盖原文。"""
        if call.id in self.calls:
            return self.calls[call.id]
        if call.name == "read_tool_result" and result.ok and isinstance(result.output, dict):
            # 回读页引用原始工件，不能把包装页再归档成另一个源。
            source = result.output.get("result_id")
            if not isinstance(source, str) or source not in self.entries:
                raise ToolError("unknown_result", "回读页没有本次运行登记的原始结果。")
            self.calls[call.id] = source
            return source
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
        self,
        result_id: str,
        section: str,
        offset: int,
        max_chars: int,
        *,
        max_result_chars: int | None = None,
    ) -> dict[str, Any]:
        """按原文字符偏移分页；可把整个 ToolResult 包装一并限制在发送阈值内。"""
        if section not in {"output", "arguments", "test_log", "diff", "quote"}:
            raise ToolError("missing_result_section", "不支持该结果节。")
        if offset < 0 or max_chars < 1:
            raise ToolError("invalid_result_offset", "offset 必须非负，max_chars 必须为正。")
        visited: set[str] = set()
        # 兼容旧版本归档的回读包装，每一跳都核对登记与哈希。
        while True:
            if result_id in visited or len(visited) >= 32:
                raise ToolError("invalid_result_artifact", "回读工件存在循环或过深引用。")
            visited.add(result_id)
            entry = self.entries.get(result_id)
            if entry is None:
                raise ToolError("unknown_result", "该结果 ID 未在本次运行登记。")
            raw = self._read_checked(
                self.directory / entry["file"],
                self.directory,
                entry["sha256"],
                self.config.max_result_bytes,
            )
            document = json.loads(raw)
            result = document["result"]
            old_page = result["output"]
            if document["tool"] != "read_tool_result" or not result["ok"]:
                break
            if not isinstance(old_page, dict) or not isinstance(old_page.get("result_id"), str):
                raise ToolError("invalid_result_artifact", "旧回读工件缺少源结果。")
            if section in {"output", old_page.get("section")}:
                offset += old_page.get("offset", 0)
                section = old_page.get("section", "output")
            result_id = old_page["result_id"]
        truncated = False
        if section == "test_log":
            if "test_log" not in entry:
                raise ToolError("missing_result_section", "该工具结果没有已登记的测试日志。")
            log = self._read_checked(
                self.run_dir / entry["test_log"],
                self.run_dir,
                entry["test_log_sha256"],
                4 * 1024 * 1024,
            )
            value: Any = log.decode("utf-8", errors="replace")
            truncated = entry["test_log_truncated"]
        elif section == "arguments":
            value = document["arguments"]
        else:
            value = result["output"]
            if section in {"diff", "quote"}:
                if not isinstance(value, dict) or not isinstance(value.get(section), str):
                    raise ToolError("missing_result_section", "该结果没有对应的代码或diff原文节。")
                value = value[section]
        text = value if isinstance(value, str) else json_text(value)
        if offset > len(text):
            raise ToolError("invalid_result_offset", "offset 超过结果长度，请使用 next_offset。")
        requested_end = min(len(text), offset + max_chars)

        def make_page(end: int) -> dict[str, Any]:
            """所有偏移始终对应源内容；JSON 转义只参与页面大小计量。"""
            complete = offset == 0 and end == len(text)
            return {
                "result_id": result_id,
                "tool": entry["tool"],
                "section": section,
                "original_ok": result["ok"],
                "original_error_type": result["error_type"],
                "content": value if complete else text[offset:end],
                "content_format": "json" if complete and not isinstance(value, str) else "text",
                "offset": offset,
                "next_offset": end if end < len(text) else None,
                "offset_unit": "characters",
                "total_chars": len(text),
                "source_truncated": truncated,
                "page_limited_by_budget": end < requested_end,
            }

        page = make_page(requested_end)
        if max_result_chars is None:
            return page

        def fits(candidate: dict[str, Any]) -> bool:
            """预留 ToolResult 与所有分页元数据，防止读取页再次触发预览。"""
            return (
                len(json_text(ToolResult(ok=True, output=candidate).model_dump(mode="json")))
                <= max_result_chars
            )

        if fits(page):
            return page
        low, high = offset, requested_end
        if not fits(make_page(low)):
            raise ToolError("result_page_limit", "分页元数据超出发送上限。")
        while low < high:
            middle = (low + high + 1) // 2
            if fits(make_page(middle)):
                low = middle
            else:
                high = middle - 1
        if low == offset and offset < len(text):
            raise ToolError("result_page_limit", "发送上限不足以容纳一个原文字符。")
        return make_page(low)
