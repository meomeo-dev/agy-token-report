"""Source model for OpenCode SQLite messages and parts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar, Optional, Tuple

from .._shared import SourceRecord


@dataclass(frozen=True)
class OpenCodeSourceRecord(SourceRecord):
    """One OpenCode message usage observation."""

    MODEL_SLUG: ClassVar[str] = "opencode_sqlite_message_v1"

    database_id: Optional[str] = None
    account_id: Optional[str] = None
    installation_id: Optional[str] = None
    message_id: Optional[str] = None
    parent_id: Optional[str] = None
    role: Optional[str] = None
    provider_id: Optional[str] = None
    model_id: Optional[str] = None
    model_variant: Optional[str] = None
    finish_reason: Optional[str] = None
    workspace_uri: Optional[str] = None
    part_types: Tuple[str, ...] = ()
    tool_names: Tuple[str, ...] = ()
    is_subtask: bool = False
    reported_cost: Optional[float] = None
