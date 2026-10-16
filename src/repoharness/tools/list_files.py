"""List one directory so the model can discover files before reading them."""

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from repoharness.contracts import ToolDefinition
from repoharness.tools.workspace import IGNORED_DIRS, private_name, resolve_path


class ListFilesArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    path: str = "."
    max_entries: int = Field(default=100, ge=1, le=300)


class ListFilesTool:
    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace.resolve()

    @property
    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="list_files",
            description="List files and directories at a workspace-relative path.",
            parameters=ListFilesArgs.model_json_schema(),
        )

    def invoke(self, arguments: dict[str, Any]) -> str:
        args = ListFilesArgs.model_validate(arguments)
        directory = resolve_path(self.workspace, args.path)
        entries: list[dict[str, str]] = []
        for candidate in sorted(directory.iterdir(), key=lambda p: p.name):
            if candidate.name in IGNORED_DIRS or private_name(candidate.name):
                continue
            try:
                path = resolve_path(self.workspace, str(candidate))
            except (PermissionError, OSError):
                continue
            entries.append(
                {
                    "path": candidate.relative_to(self.workspace).as_posix(),
                    "type": "directory" if path.is_dir() else "file",
                }
            )
            if len(entries) == args.max_entries:
                break
        return json.dumps(
            {"entries": entries, "limit_reached": len(entries) == args.max_entries},
            ensure_ascii=False,
        )
