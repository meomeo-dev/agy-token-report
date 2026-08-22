"""Canonical Codex event model."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import ClassVar, Mapping, Optional, Tuple

from .._shared import RawAttributeEvent


@dataclass(frozen=True)
class CodexCanonicalAttributes:
    account_key: str = "unknown"
    account_status: str = "unknown"
    tool_installation_key: Optional[str] = None
    binding_key: Optional[str] = None
    model_provider: Optional[str] = None
    cwd_key: Optional[str] = None
    turn_key: Optional[str] = None
    call_key: Optional[str] = None
    forked_from_key: Optional[str] = None
    source_event_type: str = "unknown"
    cumulative_usage: Mapping[str, Optional[int]] = field(default_factory=dict)
    last_token_usage: Mapping[str, Optional[int]] = field(default_factory=dict)
    coverage: Mapping[str, Optional[int]] = field(default_factory=dict)
    tool_sequence: Tuple[str, ...] = ()


@dataclass(frozen=True)
class CodexCanonicalEvent(RawAttributeEvent):
    provider: str = field(default="openai", init=False)
    client: str = field(default="codex", init=False)
    MODEL_SLUG: ClassVar[str] = "codex_canonical_v1"
    CANONICAL_SCHEMA_VERSION: ClassVar[str] = "raw_event_v1"
    attributes: CodexCanonicalAttributes = field(
        default_factory=CodexCanonicalAttributes
    )
