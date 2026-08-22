"""Source model for Google Antigravity CLI (agy) conversation databases."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import ClassVar, Mapping, Optional

from .._shared import SourceRecord


@dataclass(frozen=True)
class AgySourceRecord(SourceRecord):
    """One extracted Antigravity step or conversation usage observation.

    ``workspace_uri`` and account identifiers remain source-layer attributes;
    the privacy layer decides whether to HMAC, redact, or drop them.  The
    installation identifier distinguishes multiple agy configurations on one
    device without treating the account as a device property.
    """

    MODEL_SLUG: ClassVar[str] = "agy_sqlite_conversation_v1"

    account_id: Optional[str] = None
    installation_id: Optional[str] = None
    conversation_id: Optional[str] = None
    workspace_uri: Optional[str] = None
    role_name: Optional[str] = None
    role_category: Optional[str] = None
    agent_id: Optional[str] = None
    model_id: Optional[int] = None
    step_index: Optional[int] = None
    request_started_at: Optional[float] = None
    request_finished_at: Optional[float] = None
    step_type: Optional[int] = None
    step_status: Optional[int] = None
    account_resolution: str = "unknown"
    raw_token_fields: Mapping[str, Optional[int]] = field(default_factory=dict)
