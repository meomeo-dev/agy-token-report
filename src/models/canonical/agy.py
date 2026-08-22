"""Canonical Antigravity event model."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import ClassVar, Mapping, Optional

from .._shared import RawAttributeEvent


@dataclass(frozen=True)
class AgyCanonicalAttributes:
    account_key: str = "unknown"
    account_status: str = "unknown"
    tool_installation_key: Optional[str] = None
    binding_key: Optional[str] = None
    workspace_key: Optional[str] = None
    source_installation_key: Optional[str] = None
    session_key: Optional[str] = None
    project_key: Optional[str] = None
    role_name: Optional[str] = None
    role_category: Optional[str] = None
    agent_key: Optional[str] = None
    source_model_id: Optional[int] = None
    step_index: Optional[int] = None
    step_type: Optional[int] = None
    step_status: Optional[int] = None
    account_resolution: str = "unknown"
    raw_token_fields: Mapping[str, Optional[int]] = field(default_factory=dict)


@dataclass(frozen=True)
class AgyCanonicalEvent(RawAttributeEvent):
    # ``init=False`` fixes the provider identity while preserving the base
    # event's required-field ordering for Python 3.8 dataclasses.
    provider: str = field(default="agy", init=False)
    client: str = field(default="antigravity-cli", init=False)
    MODEL_SLUG: ClassVar[str] = "agy_canonical_v1"
    CANONICAL_SCHEMA_VERSION: ClassVar[str] = "raw_event_v1"
    attributes: AgyCanonicalAttributes = field(default_factory=AgyCanonicalAttributes)
