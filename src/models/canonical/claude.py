"""Canonical Claude Code event model."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import ClassVar, Mapping, Optional, Tuple

from .._shared import RawAttributeEvent


@dataclass(frozen=True)
class ClaudeCanonicalAttributes:
    account_key: str = "unknown"
    account_status: str = "unknown"
    tool_installation_key: Optional[str] = None
    binding_key: Optional[str] = None
    message_key: Optional[str] = None
    parent_key: Optional[str] = None
    branch_key: Optional[str] = None
    role: Optional[str] = None
    stop_reason: Optional[str] = None
    is_sidechain: bool = False
    mcp_inventory: Tuple[str, ...] = ()
    subagent_types: Tuple[str, ...] = ()
    speed: Optional[str] = None
    cache_creation_breakdown: Mapping[str, Optional[int]] = field(
        default_factory=dict
    )


@dataclass(frozen=True)
class ClaudeCanonicalEvent(RawAttributeEvent):
    provider: str = field(default="anthropic", init=False)
    client: str = field(default="claude-code", init=False)
    MODEL_SLUG: ClassVar[str] = "claude_canonical_v1"
    CANONICAL_SCHEMA_VERSION: ClassVar[str] = "raw_event_v1"
    attributes: ClaudeCanonicalAttributes = field(
        default_factory=ClaudeCanonicalAttributes
    )
