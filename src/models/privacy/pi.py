"""Privacy model for Pi and OMP attributes."""

from dataclasses import dataclass
from typing import ClassVar

from .._shared import PrivacyProfile


@dataclass(frozen=True)
class PiPrivacyModel(PrivacyProfile):
    MODEL_SLUG: ClassVar[str] = "pi_privacy_v1"
    PRIVACY_POLICY_VERSION: ClassVar[str] = "pi-v1"


def default_profile() -> PiPrivacyModel:
    return PiPrivacyModel(
        tool="pi",
        policy_version=PiPrivacyModel.PRIVACY_POLICY_VERSION,
        keep_fields=(
            "entry_type",
            "model_id",
            "provider_id",
            "model_name",
            "api",
            "role",
            "stop_reason",
            "raw_stop_reason",
            "thinking_level",
            "session_version",
            "usage",
            "raw_cost",
            "total_tokens",
            "activity",
            "is_subagent",
        ),
        hmac_fields=(
            "account_id",
            "installation_id",
            "entry_id",
            "parent_entry_id",
            "session_id",
            "message_id",
            "response_id",
            "parent_session_id",
            "agent_id",
            "session_cwd",
        ),
        redact_fields=("tool_events",),
        drop_fields=(
            "prompt",
            "response",
            "content",
            "text",
            "thinking",
            "arguments",
            "command",
            "output",
            "details",
            "full_output_path",
            "text_signature",
            "thinking_signature",
            "tool_args",
            "source_path",
        ),
        hmac_targets={
            "account_id": "account_key",
            "installation_id": "source_installation_key",
            "entry_id": "turn_key",
            "parent_entry_id": "parent_entry_key",
            "session_id": "session_key",
            "message_id": "message_key",
            "response_id": "response_key",
            "parent_session_id": "parent_session_key",
            "agent_id": "agent_key",
            "session_cwd": "cwd_key",
        },
        hmac_scopes={
            "account_id": "account",
            "installation_id": "device",
            "entry_id": "device",
            "parent_entry_id": "device",
            "session_id": "device",
            "message_id": "device",
            "response_id": "device",
            "parent_session_id": "device",
            "agent_id": "device",
            "session_cwd": "device",
        },
    )
