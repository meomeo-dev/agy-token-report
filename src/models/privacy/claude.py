"""Privacy model for Claude Code attributes."""

from dataclasses import dataclass
from typing import ClassVar

from .._shared import PrivacyProfile


@dataclass(frozen=True)
class ClaudePrivacyModel(PrivacyProfile):
    MODEL_SLUG: ClassVar[str] = "claude_privacy_v1"
    PRIVACY_POLICY_VERSION: ClassVar[str] = "claude-v1"


def default_profile() -> ClaudePrivacyModel:
    return ClaudePrivacyModel(
        tool="claude",
        policy_version=ClaudePrivacyModel.PRIVACY_POLICY_VERSION,
        keep_fields=(
            "model_name",
            "usage",
            "cost",
            "activity",
            "role",
            "stop_reason",
            "is_sidechain",
            "speed",
            "cache_creation_breakdown",
        ),
        hmac_fields=(
            "account_id",
            "installation_id",
            "session_id",
            "message_id",
            "parent_uuid",
            "cwd",
            "git_branch",
        ),
        redact_fields=("mcp_tool_names",),
        drop_fields=("prompt", "response", "content", "tool_input", "source_path"),
        local_only_fields=("content_kinds",),
        hmac_targets={
            "account_id": "account_key",
            "installation_id": "source_installation_key",
            "session_id": "session_key",
            "message_id": "turn_key",
            "parent_uuid": "parent_key",
            "cwd": "project_key",
            "git_branch": "branch_key",
        },
        hmac_scopes={
            "account_id": "account",
            "installation_id": "device",
            "session_id": "device",
            "message_id": "device",
            "parent_uuid": "device",
            "cwd": "device",
            "git_branch": "device",
        },
    )
