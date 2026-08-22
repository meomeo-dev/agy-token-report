"""Source model for Pi and OMP append-only session records."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import ClassVar, Mapping, Optional, Tuple

from .._shared import SourceRecord, ToolEvent


@dataclass(frozen=True)
class PiSourceRecord(SourceRecord):
    """One Pi/OMP session record with content-free message metadata.

    Pi message timestamps are Unix milliseconds in the JSONL source; adapters
    normalize them to ``SourceRecord.event_time`` before constructing this type.
    """

    MODEL_SLUG: ClassVar[str] = "pi_jsonl_usage_v2"

    entry_type: str = "message"
    account_id: Optional[str] = None
    installation_id: Optional[str] = None
    entry_id: Optional[str] = None
    parent_entry_id: Optional[str] = None
    session_cwd: Optional[str] = None
    session_version: Optional[int] = None
    message_id: Optional[str] = None
    response_id: Optional[str] = None
    parent_session_id: Optional[str] = None
    provider_id: Optional[str] = None
    model_id: Optional[str] = None
    agent_id: Optional[str] = None
    api: Optional[str] = None
    role: Optional[str] = None
    stop_reason: Optional[str] = None
    raw_stop_reason: Optional[str] = None
    thinking_level: Optional[str] = None
    is_subagent: bool = False
    raw_cost: Mapping[str, Optional[float]] = field(default_factory=dict)
    total_tokens: Optional[int] = None
    tool_events: Tuple[ToolEvent, ...] = ()
