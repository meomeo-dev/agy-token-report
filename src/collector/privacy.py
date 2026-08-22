"""Field-level privacy projection for runtime events."""

from __future__ import annotations

import dataclasses
import hashlib
import hmac
import json
import re
from dataclasses import dataclass
from typing import Any, Mapping, Optional, Tuple

from src.models import PrivacyProfile, RawAttributeEvent

from .account_identity import canonical_namespace, derive_account_key


class PrivacyViolation(ValueError):
    """Raised when an event contains a field outside its privacy contract."""


@dataclass(frozen=True)
class PrivacyProjection:
    """Projected event plus content-free action metadata."""

    event: RawAttributeEvent
    metadata: Mapping[str, Any]


def _json_safe(value: Any) -> Any:
    if dataclasses.is_dataclass(value):
        return _json_safe(dataclasses.asdict(value))
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    raise TypeError("unsupported privacy value: %s" % type(value).__name__)


def _stable_bytes(value: Any) -> bytes:
    safe_value = _json_safe(value)
    encoded = json.dumps(
        safe_value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return encoded.encode("utf-8")


_FORBIDDEN_NESTED_KEYS = frozenset(
    {
        "prompt",
        "response",
        "content",
        "thinking",
        "command",
        "tool_args",
        "arguments",
        "output",
        "details",
        "full_output_path",
        "source_path",
        "local_locator",
        "fingerprint",
        "related_fingerprints",
    }
)

_IDENTITY_FIELDS = (
    "account_key",
    "tool_installation_key",
    "binding_key",
    "session_key",
    "turn_key",
    "project_key",
)


def _assert_safe_value(value: Any) -> None:
    """Reject nested content-bearing keys before a keep action can persist them."""

    if isinstance(value, Mapping):
        for key, item in value.items():
            normalized = str(key).lower()
            if normalized in _FORBIDDEN_NESTED_KEYS:
                raise PrivacyViolation("forbidden nested field")
            _assert_safe_value(item)
    elif isinstance(value, (tuple, list)):
        for item in value:
            _assert_safe_value(item)
    elif dataclasses.is_dataclass(value):
        _assert_safe_value(dataclasses.asdict(value))


def _project_identity(value: Optional[str], field_name: str) -> Optional[str]:
    """Require cross-device identifiers to already be opaque/HMAC values."""

    if value is None or value == "unknown":
        return value
    if not isinstance(value, str) or not value:
        raise PrivacyViolation("identity field must be an opaque string")
    if not re.fullmatch(r"hmac:[0-9a-f]{64}", value):
        raise PrivacyViolation("identity field is not opaque: %s" % field_name)
    return value


def _project_tool_events(value: Any, profile: PrivacyProfile) -> Tuple[Any, ...]:
    """Apply the profile to structural tool events, never to their arguments."""

    if not value:
        return ()
    action_fields = {
        "keep": profile.keep_fields,
        "hmac": profile.hmac_fields,
        "redact": profile.redact_fields,
        "drop": profile.drop_fields,
        "local_only": profile.local_only_fields,
    }
    action = next(
        (name for name, fields in action_fields.items() if "tool_events" in fields),
        "drop",
    )
    if action != "keep":
        return ()
    events = []
    for item in value:
        if not isinstance(item, Mapping):
            if dataclasses.is_dataclass(item):
                item = dataclasses.asdict(item)
            else:
                raise PrivacyViolation("tool event must be structured")
        allowed = {"position", "tool_class", "tool_name"}
        if set(item) - allowed:
            raise PrivacyViolation("tool event contains unsupported fields")
        if not isinstance(item.get("position"), int) or item["position"] < 0:
            raise PrivacyViolation("tool event position is invalid")
        tool_class = item.get("tool_class")
        if not isinstance(tool_class, str) or not tool_class:
            raise PrivacyViolation("tool event class is invalid")
        events.append(
            {
                "position": item["position"],
                "tool_class": tool_class,
                "tool_name": item.get("tool_name"),
            }
        )
    return tuple(events)


class PrivacyProjector:
    """Apply a tool profile before an event can reach the local outbox."""

    def __init__(
        self,
        hmac_secret: bytes,
        *,
        hmac_secrets: Optional[Mapping[str, bytes]] = None,
        strict_unknown: bool = True,
    ) -> None:
        if not hmac_secret:
            raise ValueError("hmac_secret must not be empty")
        self.hmac_secret = bytes(hmac_secret)
        self.hmac_secrets = {
            "default": self.hmac_secret,
            "device": self.hmac_secret,
        }
        for scope, secret in (hmac_secrets or {}).items():
            if not scope or not secret:
                raise ValueError("HMAC scope and secret must not be empty")
            self.hmac_secrets[str(scope)] = bytes(secret)
        self.strict_unknown = strict_unknown

    def project_attributes(
        self,
        attributes: Mapping[str, Any],
        profile: PrivacyProfile,
        *,
        account_namespace: Optional[str] = None,
    ) -> Tuple[Mapping[str, Any], Mapping[str, Any]]:
        if not isinstance(attributes, Mapping):
            raise PrivacyViolation("attributes must be a mapping")
        actions = []
        projected = {}
        redacted_fields = []
        known = set(
            profile.keep_fields
            + profile.hmac_fields
            + profile.redact_fields
            + profile.drop_fields
            + profile.local_only_fields
        )
        for field_name, value in attributes.items():
            field_name = str(field_name)
            if field_name not in known:
                if self.strict_unknown:
                    raise PrivacyViolation("unknown field")
                actions.append("drop")
                continue
            if field_name in profile.keep_fields:
                _assert_safe_value(value)
                projected[field_name] = _json_safe(value)
                actions.append("keep")
            elif field_name in profile.hmac_fields:
                if value is not None:
                    scope = profile.hmac_scopes.get(field_name, "default")
                    secret = self.hmac_secrets.get(scope)
                    if secret is None:
                        if scope == "account":
                            actions.append("hmac_unavailable")
                            continue
                        raise PrivacyViolation("missing HMAC scope secret")
                    target = profile.hmac_targets.get(field_name, field_name)
                    if scope == "account" and field_name == "account_id":
                        namespace = canonical_namespace(account_namespace)
                        if namespace is None:
                            actions.append("account_namespace_missing")
                            continue
                        try:
                            projected[target] = derive_account_key(
                                secret, namespace, value
                            )
                        except ValueError as exc:
                            raise PrivacyViolation("account identity is invalid") from exc
                    else:
                        message = (
                            scope + "\x1f" + profile.tool + "\x1f" + field_name + "\x1f"
                        ).encode("utf-8") + _stable_bytes(value)
                        projected[target] = "hmac:" + hmac.new(
                            secret, message, hashlib.sha256
                        ).hexdigest()
                actions.append("hmac")
            elif field_name in profile.redact_fields:
                redacted_fields.append(field_name)
                actions.append("redact")
            elif field_name in profile.drop_fields:
                actions.append("drop")
            else:
                actions.append("local_only")
        metadata = {
            "status": "sanitized",
            "policy_version": profile.policy_version,
            "actions": tuple(sorted(set(actions))),
            "redacted_fields": tuple(sorted(redacted_fields)),
            "action_count": len(actions),
        }
        return projected, metadata

    def project_event(
        self,
        event: RawAttributeEvent,
        profile: PrivacyProfile,
    ) -> PrivacyProjection:
        attributes = event.attributes
        if dataclasses.is_dataclass(attributes):
            attributes = dataclasses.asdict(attributes)
        projected, metadata = self.project_attributes(
            attributes,
            profile,
            account_namespace=event.account_namespace,
        )
        identity = {}
        for field_name in _IDENTITY_FIELDS:
            value = projected.get(field_name, getattr(event, field_name))
            identity[field_name] = _project_identity(value, field_name)
        if "account_namespace_missing" in metadata["actions"]:
            identity["account_key"] = "unknown"
        identity["session_key"] = _project_identity(
            projected.get("session_key", identity["session_key"]),
            "session_key",
        )
        identity["project_key"] = _project_identity(
            projected.get("project_key", identity["project_key"]),
            "project_key",
        )
        account_key = identity["account_key"]
        account_status = event.account_status
        if account_key not in (None, "unknown"):
            account_status = "identified"
        elif attributes.get("account_id") not in (None, ""):
            actions = metadata["actions"]
            if "hmac_unavailable" in actions:
                account_status = "secret_unavailable"
            elif "account_namespace_missing" in actions:
                account_status = "invalid"
        metadata = dict(metadata)
        metadata["account_status"] = account_status
        tool_events = _project_tool_events(event.tool_events, profile)
        versions = dataclasses.replace(
            event.model_versions,
            privacy_policy_version=profile.policy_version,
        )
        return PrivacyProjection(
            event=dataclasses.replace(
                event,
                model_versions=versions,
                attributes=projected,
                tool_events=tool_events,
                account_status=account_status,
                **identity,
            ),
            metadata=metadata,
        )
