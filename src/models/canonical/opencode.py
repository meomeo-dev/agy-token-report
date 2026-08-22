"""Canonical OpenCode event model."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import ClassVar, Optional, Tuple

from .._shared import RawAttributeEvent


@dataclass(frozen=True)
class OpenCodeCanonicalAttributes:
    account_key: str = "unknown"
    account_status: str = "unknown"
    tool_installation_key: Optional[str] = None
    binding_key: Optional[str] = None
    database_key: Optional[str] = None
    provider_id: Optional[str] = None
    model_id: Optional[str] = None
    model_variant: Optional[str] = None
    finish_reason: Optional[str] = None
    role: Optional[str] = None
    reported_cost: Optional[float] = None
    message_key: Optional[str] = None
    parent_session_key: Optional[str] = None
    channel: Optional[str] = None
    is_subtask: bool = False
    part_types: Tuple[str, ...] = ()


@dataclass(frozen=True)
class OpenCodeCanonicalEvent(RawAttributeEvent):
    provider: str = field(default="openai-compatible", init=False)
    client: str = field(default="opencode", init=False)
    MODEL_SLUG: ClassVar[str] = "opencode_canonical_v1"
    CANONICAL_SCHEMA_VERSION: ClassVar[str] = "raw_event_v1"
    attributes: OpenCodeCanonicalAttributes = field(
        default_factory=OpenCodeCanonicalAttributes
    )
