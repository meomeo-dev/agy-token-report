"""Hub/event-store model for Codex events."""

from dataclasses import dataclass
from typing import ClassVar

from .._shared import StorageEvent


@dataclass(frozen=True)
class CodexStorageEvent(StorageEvent):
    tool: ClassVar[str] = "codex"
    MODEL_SLUG: ClassVar[str] = "codex_storage_v1"
    STORAGE_SCHEMA_VERSION: ClassVar[str] = "storage_event_v1"
    logical_scope: str = "rollout_event"
