"""Canonical Pi and OMP event model."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import ClassVar, Mapping, Optional, Tuple

from .._shared import RawAttributeEvent


@dataclass(frozen=True)
class PiCanonicalAttributes:
    account_key: str = "unknown"
    account_status: str = "unknown"
    tool_installation_key: Optional[str] = None
    binding_key: Optional[str] = None
    entry_key: Optional[str] = None
    parent_entry_key: Optional[str] = None
    response_key: Optional[str] = None
    agent_key: Optional[str] = None
    parent_session_key: Optional[str] = None
    cwd_key: Optional[str] = None
    model_id: Optional[str] = None
    api: Optional[str] = None
    role: Optional[str] = None
    entry_type: str = "message"
    session_version: Optional[int] = None
    stop_reason: Optional[str] = None
    raw_stop_reason: Optional[str] = None
    thinking_level: Optional[str] = None
    is_subagent: bool = False
    raw_cost: Mapping[str, Optional[float]] = field(default_factory=dict)
    total_tokens: Optional[int] = None
    tool_sequence: Tuple[str, ...] = ()


@dataclass(frozen=True)
class PiCanonicalEvent(RawAttributeEvent):
    provider: str = field(default="openai-compatible", init=False)
    client: str = field(default="pi", init=False)
    MODEL_SLUG: ClassVar[str] = "pi_canonical_v1"
    CANONICAL_SCHEMA_VERSION: ClassVar[str] = "raw_event_v1"
    attributes: PiCanonicalAttributes = field(default_factory=PiCanonicalAttributes)
