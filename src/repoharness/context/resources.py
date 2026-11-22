"""索引已执行工具产生的材料，供统一状态查询、候选关联和历史保护使用。"""

import hashlib
import json
from typing import Any

from repoharness.contracts import ToolCall, ToolResult
from repoharness.tools.base import ToolError

SOURCE_TOOLS = {
    "read_file",
    "read_review_file",
    "search_text",
    "run_tests",
    "edit_file",
    "git_diff",
    "github_issue",
    "github_pr",
    "prepare_repository",
}


class ObservedSources:
    """只登记真实观察；模型提供的任意路径或 ID 不能成为证据。"""

    def __init__(self, initial: dict[str, str]) -> None:
        """初始化本会话来源索引和版本信息，不读取磁盘或模型记忆。"""
        self.initial = initial
        self.records: dict[str, dict[str, Any]] = {}
        self.aliases: dict[str, str] = {}
        self.keys: dict[str, str] = {}

    def observe(self, call: ToolCall, result: ToolResult) -> None:
        """合并同版本同范围的重复读取，编辑后标记相关材料与旧测试失效。"""
        data = result.output if isinstance(result.output, dict) else {}
        if call.name == "read_tool_result" and result.ok:
            source = self.aliases.get(str(data.get("result_id")))
            if source is not None:
                self.aliases[call.id] = source
                # 后续翻页保留原始材料调用与最近一页，防止把根引用挤出保护集。
                self.records[source]["_call_ids"] = [
                    self.records[source]["_call_ids"][0],
                    call.id,
                ]
            return
        if call.name not in SOURCE_TOOLS or (not result.ok and call.name != "run_tests"):
            return
        try:
            args = json.loads(call.arguments)
        except (ValueError, TypeError):
            return
        if not isinstance(args, dict):
            return
        path = data.get("path") or args.get("path") or args.get("file_path")
        if call.name == "edit_file" and result.ok:
            for record in self.records.values():
                if record.get("path") == path or record["tool"] in {"run_tests", "search_text"}:
                    record["stale"] = True
            self.initial["workspace_version"] = data.get("workspace_version", "")
        text = data.get("quote", data.get("diff", result.output))
        excerpt = text[:160] if isinstance(text, str) else ""
        start = data.get("start_line", args.get("start_line"))
        end = data.get("end_line", args.get("end_line"))
        if call.name == "read_file" and isinstance(text, str):
            start = start or 1
            end = start + max(0, len(text.splitlines()) - 1)
        details = {
            "tool": call.name,
            "comparison_kind": data.get("comparison_kind"),
            "from_version": data.get("from_version"),
            "to_version": data.get("to_version"),
            "path": path,
            "side": data.get("side", args.get("side")),
            "start_line": start,
            "end_line": end,
            "offset": args.get("offset", 0) if "diff" in data else None,
            "next_offset": data.get("next_offset"),
            "query": args.get("query"),
            "workspace_version": data.get(
                "workspace_version", self.initial.get("workspace_version")
            ),
            "snapshot_version": data.get("snapshot_version", self.initial.get("head_version")),
            "file_sha256": data.get("file_sha256"),
        }
        key = json.dumps(details, sort_keys=True, ensure_ascii=False)
        if call.name in {"github_issue", "github_pr"}:
            details.update(
                method=args.get("method", "get"),
                page=args.get("page", 1),
                payload_sha256=hashlib.sha256(
                    json.dumps(data, sort_keys=True, ensure_ascii=False).encode()
                ).hexdigest(),
            )
            key = json.dumps(details, sort_keys=True, ensure_ascii=False)
        identifier = self.keys.get(key, f"source-{len(self.records) + 1:03d}")
        previous = self.records.get(identifier)
        self.keys[key] = identifier
        self.records[identifier] = {
            "id": identifier,
            **details,
            "excerpt": excerpt,
            "evidence_id": data.get("id") if call.name == "read_review_file" else None,
            "stale": False,
            "_call_ids": [call.id],
        }
        if previous is not None and "result_id" in previous:
            self.records[identifier]["result_id"] = previous["result_id"]
        self.aliases[identifier] = identifier
        self.aliases[call.id] = identifier
        evidence = self.records[identifier]["evidence_id"]
        if evidence is not None:
            self.aliases[evidence] = identifier

    def bind_result(self, call_id: str, result_id: str) -> None:
        """把原始工件 ID 关联到对应材料，回读仍沿用同一个源。"""
        identifier = self.aliases.get(call_id)
        if identifier is not None:
            self.records[identifier]["result_id"] = result_id
            self.aliases[result_id] = identifier

    def resolve(self, identifier: str, *, allow_stale: bool = False) -> str:
        """仅接受已观察的来源 ID、证据 ID、调用 ID 或结果 ID。"""
        source = self.aliases.get(identifier)
        if source is None:
            raise ToolError("unknown_source", "引用未登记，请先查询 task_state 的来源索引。")
        if self.records[source]["stale"] and not allow_stale:
            raise ToolError("stale_source", "引用对应已修改文件或旧测试，请重新读取或执行。")
        return source

    def view(self, identifier: str) -> dict[str, Any]:
        """只导出来源元数据和短摘录，不暴露内部映射或整个工具正文。"""
        return {
            k: v
            for k, v in self.records[identifier].items()
            if not k.startswith("_") and v is not None and v != ""
        }

    def calls_for(self, identifiers: set[str]) -> set[str]:
        """返回仍有效来源的所有调用 ID，用于保护历史或恢复其发送预览。"""
        return {
            call
            for identifier in identifiers
            if identifier in self.records and not self.records[identifier]["stale"]
            for call in self.records[identifier]["_call_ids"]
        }

    def inspect(self, path: str | None, offset: int, limit: int) -> dict[str, Any]:
        """对内存中的完整来源目录分页，不扫描仓库或评测资料。"""
        selected = [
            identifier
            for identifier, source in self.records.items()
            if path is None or path.casefold() in str(source.get("path", "")).casefold()
        ]
        end = offset + limit
        return {
            "sources": [self.view(i) for i in selected[offset:end]],
            "total_sources": len(selected),
            "next_offset": end if end < len(selected) else None,
        }
