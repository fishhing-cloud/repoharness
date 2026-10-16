"""Bounded literal text search; the model chooses what to inspect next."""

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from repoharness.contracts import ToolDefinition
from repoharness.tools.workspace import iter_files, resolve_path


class SearchTextArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    query: str = Field(min_length=1)
    path: str = "."
    max_matches: int = Field(default=20, ge=1, le=100)


class SearchTextTool:
    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace.resolve()

    @property
    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="search_text",
            description="Search a literal string in UTF-8 files; return paths, lines and snippets.",
            parameters=SearchTextArgs.model_json_schema(),
        )

    def invoke(self, arguments: dict[str, Any]) -> str:
        args = SearchTextArgs.model_validate(arguments)
        path = resolve_path(self.workspace, args.path)
        matches: list[dict[str, Any]] = []
        scanned = 0
        limited = False
        for file in iter_files(self.workspace, path):
            if scanned >= 300:
                limited = True
                break
            scanned += 1
            try:
                with file.open("rb") as stream:
                    raw = stream.read(512001)
                if len(raw) > 512000 or b"\x00" in raw:
                    continue
                text = raw.decode("utf-8")
            except (OSError, UnicodeError):
                continue
            for number, line in enumerate(text.splitlines(), start=1):
                if args.query in line:
                    matches.append(
                        {
                            "path": file.relative_to(self.workspace).as_posix(),
                            "line": number,
                            "text": line[:500],
                        }
                    )
                    if len(matches) == args.max_matches:
                        limited = True
                        break
            if limited:
                break
        return json.dumps(
            {"matches": matches, "scanned_files": scanned, "limit_reached": limited},
            ensure_ascii=False,
        )
