"""Privacy model for OpenCode attributes."""

from dataclasses import dataclass
from typing import ClassVar

from .._shared import PrivacyProfile


@dataclass(frozen=True)
class OpenCodePrivacyModel(PrivacyProfile):
    MODEL_SLUG: ClassVar[str] = "opencode_privacy_v1"
    PRIVACY_POLICY_VERSION: ClassVar[str] = "opencode-v1"


def default_profile() -> OpenCodePrivacyModel:
    return OpenCodePrivacyModel(
        tool="opencode",
        policy_version=OpenCodePrivacyModel.PRIVACY_POLICY_VERSION,
        keep_fields=(
            "provider_id",
            "model_id",
            "usage",
            "cost",
            "part_types",
            "role",
            "variant",
            "finish",
            "is_subtask",
            "reported_cost",
        ),
        hmac_fields=(
            "account_id",
            "installation_id",
            "database_id",
            "session_id",
            "message_id",
            "parent_id",
            "workspace_uri",
        ),
        redact_fields=("tool_names",),
        drop_fields=("content", "tool_args", "source_path"),
        hmac_targets={
            "account_id": "account_key",
            "installation_id": "source_installation_key",
            "database_id": "database_key",
            "session_id": "session_key",
            "message_id": "turn_key",
            "parent_id": "parent_key",
            "workspace_uri": "project_key",
        },
        hmac_scopes={
            "account_id": "account",
            "installation_id": "device",
            "database_id": "device",
            "session_id": "device",
            "message_id": "device",
            "parent_id": "device",
            "workspace_uri": "device",
        },
    )
