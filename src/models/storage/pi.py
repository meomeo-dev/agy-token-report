"""Hub/event-store model for Pi and OMP events."""

from dataclasses import dataclass
from typing import ClassVar

from .._shared import StorageEvent


@dataclass(frozen=True)
class PiStorageEvent(StorageEvent):
    tool: ClassVar[str] = "pi"
    MODEL_SLUG: ClassVar[str] = "pi_storage_v1"
    STORAGE_SCHEMA_VERSION: ClassVar[str] = "storage_event_v1"
    logical_scope: str = "response_usage"
