"""Analytical fact model for Codex usage."""

from dataclasses import dataclass, field
from typing import ClassVar, Mapping, Optional

from .._shared import UsageFact


@dataclass(frozen=True)
class CodexUsageFact(UsageFact):
    MODEL_SLUG: ClassVar[str] = "codex_usage_fact_v1"
    PROJECTION_VERSION: ClassVar[str] = "usage_fact_v1"
    model_provider: Optional[str] = None
    turn_key: Optional[str] = None
    forked_from_key: Optional[str] = None
    cumulative_usage: Mapping[str, Optional[int]] = field(default_factory=dict)
    last_token_usage: Mapping[str, Optional[int]] = field(default_factory=dict)
    coverage: Mapping[str, Optional[int]] = field(default_factory=dict)
