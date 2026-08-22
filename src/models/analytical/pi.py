"""Analytical fact model for Pi and OMP usage."""

from dataclasses import dataclass, field
from typing import ClassVar, Mapping, Optional

from .._shared import UsageFact


@dataclass(frozen=True)
class PiUsageFact(UsageFact):
    MODEL_SLUG: ClassVar[str] = "pi_usage_fact_v1"
    PROJECTION_VERSION: ClassVar[str] = "usage_fact_v1"
    entry_type: Optional[str] = None
    model_id: Optional[str] = None
    provider_id: Optional[str] = None
    api: Optional[str] = None
    role: Optional[str] = None
    agent_key: Optional[str] = None
    parent_session_key: Optional[str] = None
    cwd_key: Optional[str] = None
    stop_reason: Optional[str] = None
    thinking_level: Optional[str] = None
    session_version: Optional[int] = None
    is_subagent: bool = False
    raw_cost: Mapping[str, Optional[float]] = field(default_factory=dict)
    total_tokens: Optional[int] = None
