"""Analytical fact model for OpenCode usage."""

from dataclasses import dataclass
from typing import ClassVar, Optional, Tuple

from .._shared import UsageFact


@dataclass(frozen=True)
class OpenCodeUsageFact(UsageFact):
    MODEL_SLUG: ClassVar[str] = "opencode_usage_fact_v1"
    PROJECTION_VERSION: ClassVar[str] = "usage_fact_v1"
    provider_id: Optional[str] = None
    model_id: Optional[str] = None
    model_variant: Optional[str] = None
    finish_reason: Optional[str] = None
    role: Optional[str] = None
    reported_cost: Optional[float] = None
    channel: Optional[str] = None
    parent_session_key: Optional[str] = None
    is_subtask: bool = False
    part_types: Tuple[str, ...] = ()
