"""Privacy model for Codex attributes."""

from dataclasses import dataclass
from typing import ClassVar

from .._shared import PrivacyProfile


@dataclass(frozen=True)
class CodexPrivacyModel(PrivacyProfile):
    MODEL_SLUG: ClassVar[str] = "codex_privacy_v1"
    PRIVACY_POLICY_VERSION: ClassVar[str] = "codex-v1"


def default_profile() -> CodexPrivacyModel:
    return CodexPrivacyModel(
        tool="codex",
        policy_version=CodexPrivacyModel.PRIVACY_POLICY_VERSION,
        keep_fields=(
            "event_type",
            "model_provider",
            "model_name",
            "usage",
            "activity",
            "cumulative_usage",
            "last_token_usage",
            "coverage",
        ),
        hmac_fields=(
            "account_id",
            "installation_id",
            "session_id",
            "turn_id",
            "call_id",
            "cwd",
            "forked_from_id",
        ),
        drop_fields=("content", "command", "tool_args", "source_path"),
        hmac_targets={
            "account_id": "account_key",
            "installation_id": "source_installation_key",
            "session_id": "session_key",
            "turn_id": "turn_key",
            "call_id": "call_key",
            "cwd": "project_key",
            "forked_from_id": "forked_from_key",
        },
        hmac_scopes={
            "account_id": "account",
            "installation_id": "device",
            "session_id": "device",
            "turn_id": "device",
            "call_id": "device",
            "cwd": "device",
            "forked_from_id": "device",
        },
    )
