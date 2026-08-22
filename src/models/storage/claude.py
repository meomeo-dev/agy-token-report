"""Hub/event-store model for Claude Code events."""

from dataclasses import dataclass
from typing import ClassVar

from .._shared import StorageEvent


@dataclass(frozen=True)
class ClaudeStorageEvent(StorageEvent):
    tool: ClassVar[str] = "claude"
    MODEL_SLUG: ClassVar[str] = "claude_storage_v1"
    STORAGE_SCHEMA_VERSION: ClassVar[str] = "storage_event_v1"
    logical_scope: str = "assistant_usage"
