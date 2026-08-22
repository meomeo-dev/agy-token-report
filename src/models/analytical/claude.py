"""Analytical fact model for Claude Code usage."""

from dataclasses import dataclass
from dataclasses import field
from typing import ClassVar, Mapping, Optional, Tuple

from .._shared import UsageFact


@dataclass(frozen=True)
class ClaudeUsageFact(UsageFact):
    MODEL_SLUG: ClassVar[str] = "claude_usage_fact_v1"
    PROJECTION_VERSION: ClassVar[str] = "usage_fact_v1"
    branch_key: Optional[str] = None
    is_sidechain: bool = False
    mcp_servers: Tuple[str, ...] = ()
    subagent_types: Tuple[str, ...] = ()
    role: Optional[str] = None
    stop_reason: Optional[str] = None
    speed: Optional[str] = None
    cache_creation_breakdown: Mapping[str, Optional[int]] = field(
        default_factory=dict
    )
