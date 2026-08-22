"""Source model for Codex JSONL rollout and token-count records."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import ClassVar, Mapping, Optional

from .._shared import SourceRecord


@dataclass(frozen=True)
class CodexSourceRecord(SourceRecord):
    """One Codex event before fork/replay and cumulative-counter handling."""

    MODEL_SLUG: ClassVar[str] = "codex_jsonl_rollout_v1"

    event_type: str = "unknown"
    account_id: Optional[str] = None
    installation_id: Optional[str] = None
    session_meta_id: Optional[str] = None
    turn_id: Optional[str] = None
    call_id: Optional[str] = None
    model_provider: Optional[str] = None
    cwd: Optional[str] = None
    started_at: Optional[float] = None
    duration_ms: Optional[int] = None
    tool_name: Optional[str] = None
    cumulative_usage: Mapping[str, Optional[int]] = field(default_factory=dict)
    last_token_usage: Mapping[str, Optional[int]] = field(default_factory=dict)
    coverage: Mapping[str, Optional[int]] = field(default_factory=dict)
    forked_from_id: Optional[str] = None
