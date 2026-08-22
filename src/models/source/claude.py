"""Source model for Claude Code JSONL journal records."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import ClassVar, Mapping, Optional, Tuple

from .._shared import SourceRecord


@dataclass(frozen=True)
class ClaudeSourceRecord(SourceRecord):
    """One Claude usage-bearing assistant record without message content."""

    MODEL_SLUG: ClassVar[str] = "claude_jsonl_usage_v1"

    message_id: Optional[str] = None
    account_id: Optional[str] = None
    installation_id: Optional[str] = None
    parent_uuid: Optional[str] = None
    cwd: Optional[str] = None
    git_branch: Optional[str] = None
    role: Optional[str] = None
    stop_reason: Optional[str] = None
    is_sidechain: bool = False
    tool_names: Tuple[str, ...] = ()
    mcp_tool_names: Tuple[str, ...] = ()
    content_kinds: Tuple[str, ...] = ()
    reported_cost: Optional[float] = None
    speed: Optional[str] = None
    cache_creation_breakdown: Mapping[str, Optional[int]] = field(
        default_factory=dict
    )
