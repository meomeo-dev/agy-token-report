"""Privacy model for Antigravity attributes."""

from dataclasses import dataclass
from typing import ClassVar

from .._shared import PrivacyProfile


@dataclass(frozen=True)
class AgyPrivacyModel(PrivacyProfile):
    """Keep usage/model/activity; HMAC account, workspace and agent identity."""

    MODEL_SLUG: ClassVar[str] = "agy_privacy_v1"
    PRIVACY_POLICY_VERSION: ClassVar[str] = "agy-v1"


def default_profile() -> AgyPrivacyModel:
    return AgyPrivacyModel(
        tool="agy",
        policy_version=AgyPrivacyModel.PRIVACY_POLICY_VERSION,
        keep_fields=(
            "model_id",
            "usage",
            "cost",
            "activity",
            "role_category",
            "raw_token_fields",
            "step_index",
            "step_type",
            "step_status",
            "account_resolution",
        ),
        hmac_fields=(
            "account_id",
            "installation_id",
            "conversation_id",
            "workspace_uri",
            "agent_id",
        ),
        drop_fields=("prompt", "response", "source_path", "file_content"),
        local_only_fields=("role_name",),
        hmac_targets={
            "account_id": "account_key",
            "installation_id": "source_installation_key",
            "conversation_id": "session_key",
            "workspace_uri": "project_key",
            "agent_id": "agent_key",
        },
        hmac_scopes={
            "account_id": "account",
            "installation_id": "device",
            "conversation_id": "device",
            "workspace_uri": "device",
            "agent_id": "device",
        },
    )
