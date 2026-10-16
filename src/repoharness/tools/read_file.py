"""One bounded, read-only tool is enough to demonstrate the day-one loop."""

from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from repoharness.contracts import ToolDefinition
from repoharness.tools.workspace import resolve_path


class ReadFileArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    path: str = Field(min_length=1)
    max_chars: int = Field(default=16000, ge=1, le=32000)


class ReadFileTool:
    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace.resolve()
        if not self.workspace.is_dir():
            raise ValueError("workspace must be an existing directory.")

    @property
    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="read_file",
            description="Read a UTF-8 file within the configured workspace. No file is modified.",
            parameters=ReadFileArgs.model_json_schema(),
        )

    def invoke(self, arguments: dict[str, Any]) -> str:
        args = ReadFileArgs.model_validate(arguments)
        path = resolve_path(self.workspace, args.path)
        with path.open("r", encoding="utf-8") as stream:
            content = stream.read(args.max_chars + 1)
        if len(content) > args.max_chars:
            return content[: args.max_chars] + "\n[truncated; day-one read limit reached]"
        return content
