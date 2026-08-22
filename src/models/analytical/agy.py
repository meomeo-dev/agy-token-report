"""Analytical fact model for Antigravity usage."""

from dataclasses import dataclass
from typing import ClassVar
from typing import Optional

from .._shared import UsageFact


@dataclass(frozen=True)
class AgyUsageFact(UsageFact):
    MODEL_SLUG: ClassVar[str] = "agy_usage_fact_v1"
    PROJECTION_VERSION: ClassVar[str] = "usage_fact_v1"
    workspace_key: Optional[str] = None
    role_category: Optional[str] = None
    agent_key: Optional[str] = None
