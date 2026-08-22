"""Hub/event-store model for Antigravity events."""

from dataclasses import dataclass
from typing import ClassVar

from .._shared import StorageEvent


@dataclass(frozen=True)
class AgyStorageEvent(StorageEvent):
    tool: ClassVar[str] = "agy"
    MODEL_SLUG: ClassVar[str] = "agy_storage_v1"
    STORAGE_SCHEMA_VERSION: ClassVar[str] = "storage_event_v1"
    logical_scope: str = "conversation_step"
