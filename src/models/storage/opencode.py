"""Hub/event-store model for OpenCode events."""

from dataclasses import dataclass
from typing import ClassVar

from .._shared import StorageEvent


@dataclass(frozen=True)
class OpenCodeStorageEvent(StorageEvent):
    tool: ClassVar[str] = "opencode"
    MODEL_SLUG: ClassVar[str] = "opencode_storage_v1"
    STORAGE_SCHEMA_VERSION: ClassVar[str] = "storage_event_v1"
    logical_scope: str = "message_usage"
