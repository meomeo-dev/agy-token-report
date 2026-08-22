"""Bounded local account discovery and device-account binding facts."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import sqlite3
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence, Tuple

from src.models import DeviceAccountBinding, RawAttributeEvent

from .cursor import derive_opaque_key
from .diagnostics import datetime_to_text, text_to_datetime, utc_now


MAX_ACCOUNT_ID_BYTES = 512
MAX_ACCOUNT_FILE_BYTES = 128 * 1024
MAX_NAMESPACE_BYTES = 64
ACCOUNT_STATUSES = frozenset(
    {
        "identified",
        "missing",
        "invalid",
        "permission_denied",
        "source_unavailable",
        "resolver_unconfigured",
        "secret_unavailable",
        "unknown",
    }
)
_NAMESPACE_RE = re.compile(r"^[a-z0-9][a-z0-9._:-]{0,63}$")
_OPAQUE_RE = re.compile(r"^hmac:[0-9a-f]{64}$")
_UNSET = object()


def canonical_namespace(value: Any) -> Optional[str]:
    """Return a bounded provider namespace or ``None`` for invalid input."""

    if not isinstance(value, str):
        return None
    normalized = unicodedata.normalize("NFKC", value).strip().casefold()
    if not normalized or len(normalized.encode("utf-8")) > MAX_NAMESPACE_BYTES:
        return None
    return normalized if _NAMESPACE_RE.fullmatch(normalized) else None


def canonical_identity(value: Any) -> Optional[str]:
    """Normalize one local account clue without retaining surrounding content."""

    if not isinstance(value, str):
        return None
    normalized = unicodedata.normalize("NFKC", value).strip().casefold()
    if not normalized or len(normalized.encode("utf-8")) > MAX_ACCOUNT_ID_BYTES:
        return None
    if any(ord(character) < 0x20 or ord(character) == 0x7F for character in normalized):
        return None
    return normalized


def derive_account_key(secret: bytes, namespace: str, identity: str) -> str:
    """Derive a cross-device account key from a provider-scoped secret."""

    if not secret:
        raise ValueError("account secret must not be empty")
    normalized_namespace = canonical_namespace(namespace)
    normalized_identity = canonical_identity(identity)
    if normalized_namespace is None or normalized_identity is None:
        raise ValueError("account identity is invalid")
    message = (
        b"account/v1\x00"
        + normalized_namespace.encode("utf-8")
        + b"\x00"
        + normalized_identity.encode("utf-8")
    )
    return "hmac:" + hmac.new(secret, message, hashlib.sha256).hexdigest()


@dataclass(frozen=True)
class AccountResolution:
    """A local-only account resolution result.

    ``identity`` is raw by design, but it is never serializable by the outbox
    contract.  Callers must pass it through the privacy projector first.
    """

    identity: Optional[str]
    namespace: Optional[str]
    status: str
    diagnostic_code: Optional[str] = None

    def __post_init__(self) -> None:
        if self.status not in ACCOUNT_STATUSES:
            raise ValueError("unsupported account status")
        if self.identity is not None and canonical_identity(self.identity) is None:
            raise ValueError("account identity is invalid")
        if self.namespace is not None and canonical_namespace(self.namespace) is None:
            raise ValueError("account namespace is invalid")
        if self.status == "identified" and not self.identity:
            raise ValueError("identified account must contain an identity")
        if self.status != "identified" and self.identity is not None:
            raise ValueError("non-identified account must not contain identity")
        if self.diagnostic_code is not None:
            if not re.fullmatch(r"[a-z][a-z0-9_.-]{0,63}", self.diagnostic_code):
                raise ValueError("account diagnostic code is invalid")

    @classmethod
    def unconfigured(cls, namespace: Optional[str] = None) -> "AccountResolution":
        return cls(None, namespace, "resolver_unconfigured", "account_resolver_unconfigured")


class AccountResolver:
    """Read only explicit record paths and an optional bounded JSON identity file."""

    def __init__(
        self,
        tool: str,
        *,
        namespace: Optional[str],
        record_paths: Sequence[Sequence[str]],
        identity_file: Optional[Path] = None,
        identity_paths: Sequence[Sequence[str]] = (),
    ) -> None:
        if not isinstance(tool, str) or not tool:
            raise ValueError("account resolver tool must not be empty")
        if namespace is not None and canonical_namespace(namespace) is None:
            raise ValueError("account resolver namespace is invalid")
        self.tool = tool
        self.namespace = canonical_namespace(namespace)
        self.record_paths = _normalize_paths(record_paths)
        self.identity_paths = _normalize_paths(identity_paths)
        self.identity_file = Path(identity_file).expanduser() if identity_file else None
        self._file_value: object = _UNSET

    def resolve(self, record: Mapping[str, Any]) -> AccountResolution:
        if not isinstance(record, Mapping):
            return AccountResolution(None, self.namespace, "invalid", "account_invalid")
        resolution = self._resolve_mapping(record, self.record_paths)
        if resolution is not None:
            return resolution
        if self.identity_file is not None:
            file_result = self._read_identity_file()
            if isinstance(file_result, AccountResolution):
                return file_result
            resolution = self._resolve_mapping(file_result, self.identity_paths)
            if resolution is not None:
                return resolution
        return AccountResolution(None, self.namespace, "missing", "account_missing")

    def _resolve_mapping(
        self,
        mapping: Mapping[str, Any],
        paths: Sequence[Tuple[str, ...]],
    ) -> Optional[AccountResolution]:
        candidates = []
        invalid = False
        for path in paths:
            found, value = _lookup(mapping, path)
            if not found or value is None:
                continue
            identity = canonical_identity(value)
            if identity is None:
                invalid = True
                continue
            candidates.append(identity)
        if invalid:
            return AccountResolution(None, self.namespace, "invalid", "account_invalid")
        if not candidates:
            return None
        if len(set(candidates)) != 1:
            return AccountResolution(None, self.namespace, "invalid", "account_conflict")
        return AccountResolution(
            candidates[0], self.namespace, "identified", "account_identified"
        )

    def _read_identity_file(self) -> Any:
        if self._file_value is not _UNSET:
            return self._file_value
        path = self.identity_file
        if path is None:
            return {}
        try:
            resolved_path = path.expanduser().resolve(strict=True)
            if not resolved_path.is_file():
                result: Any = AccountResolution(
                    None, self.namespace, "permission_denied", "account_permission_denied"
                )
            else:
                raw = resolved_path.read_bytes()
                if len(raw) > MAX_ACCOUNT_FILE_BYTES:
                    result = AccountResolution(
                        None, self.namespace, "source_unavailable", "account_source_unavailable"
                    )
                else:
                    parsed = json.loads(raw.decode("utf-8"))
                    result = (
                        parsed
                        if isinstance(parsed, Mapping)
                        else AccountResolution(
                            None,
                            self.namespace,
                            "invalid",
                            "account_invalid",
                        )
                    )
        except PermissionError:
            result = AccountResolution(
                None, self.namespace, "permission_denied", "account_permission_denied"
            )
        except (OSError, UnicodeError, ValueError, TypeError):
            result = AccountResolution(
                None, self.namespace, "source_unavailable", "account_source_unavailable"
            )
        self._file_value = result
        return result


class CallableAccountResolver:
    """Compatibility adapter for an installation-provided callable resolver."""

    def __init__(self, resolver: Callable[[Mapping[str, Any]], Any], namespace: Optional[str]):
        if not callable(resolver):
            raise TypeError("account resolver must be callable")
        self.resolver = resolver
        self.namespace = canonical_namespace(namespace)

    def resolve(self, record: Mapping[str, Any]) -> AccountResolution:
        try:
            value = self.resolver(record)
        except PermissionError:
            return AccountResolution(
                None, self.namespace, "permission_denied", "account_permission_denied"
            )
        except (OSError, ValueError, TypeError):
            return AccountResolution(
                None, self.namespace, "source_unavailable", "account_source_unavailable"
            )
        if isinstance(value, AccountResolution):
            return value
        if value is None:
            return AccountResolution(None, self.namespace, "missing", "account_missing")
        identity = canonical_identity(value)
        if identity is None:
            return AccountResolution(None, self.namespace, "invalid", "account_invalid")
        return AccountResolution(identity, self.namespace, "identified", "account_identified")


def resolver_for_tool(
    tool: str,
    *,
    identity_file: Optional[Path] = None,
    identity_paths: Sequence[Sequence[str]] = (),
) -> AccountResolver:
    """Build the allowlisted resolver used by the formal CLI."""

    paths = {
        "claude": (
            ("account_id",),
            ("account", "id"),
            ("oauthAccount", "accountUuid"),
            ("oauthAccount", "emailAddress"),
        ),
        "codex": (
            ("account_id",),
            ("accountId",),
            ("chatgpt_account_id",),
            ("payload", "account_id"),
            ("payload", "info", "account_id"),
            ("payload", "info", "chatgpt_account_id"),
        ),
        "opencode": (("account_id",), ("accountId",), ("user_id",), ("userId",)),
        "pi": (("account_id",), ("accountId",), ("user_id",), ("userId",)),
    }
    default_identity_paths = {
        "claude": (("userID",), ("oauthAccount", "accountUuid")),
        "codex": (("tokens", "account_id"), ("tokens", "chatgpt_account_id")),
        "opencode": (("account_id",), ("accountId",), ("user_id",), ("userId",)),
        "pi": (("account_id",), ("accountId",), ("user_id",), ("userId",)),
    }
    namespaces = {"claude": "anthropic", "codex": "openai", "opencode": None, "pi": None}
    if tool not in paths:
        raise ValueError("unsupported account resolver tool")
    return AccountResolver(
        tool,
        namespace=namespaces[tool],
        record_paths=paths[tool],
        identity_file=identity_file,
        identity_paths=identity_paths or default_identity_paths[tool],
    )


class AccountBindingStore:
    """Persist a time-versioned device/account relationship atomically."""

    def __init__(self, connection: sqlite3.Connection, install_secret: bytes) -> None:
        if not install_secret:
            raise ValueError("install secret must not be empty")
        self.connection = connection
        self.install_secret = bytes(install_secret)

    def binding_key_for(self, event: RawAttributeEvent, valid_from: Optional[datetime] = None) -> Optional[str]:
        if event.account_status != "identified" or event.account_key == "unknown":
            return None
        if not _OPAQUE_RE.fullmatch(event.account_key):
            raise ValueError("account key must be opaque")
        namespace = canonical_namespace(event.account_namespace)
        if namespace is None:
            raise ValueError("account namespace is invalid")
        installation = event.tool_installation_key or "unknown"
        if installation != "unknown" and not _OPAQUE_RE.fullmatch(installation):
            raise ValueError("tool installation key must be opaque")
        start = _utc_datetime(valid_from or event.event_time)
        material = "\x1f".join(
            (
                event.device_key,
                event.account_key,
                namespace,
                event.provider,
                event.client,
                installation,
                start.isoformat(),
            )
        )
        return derive_opaque_key(self.install_secret, "device-account-binding", material)

    def observe(self, event: RawAttributeEvent) -> Optional[DeviceAccountBinding]:
        key = self.binding_key_for(event)
        if key is None:
            return None
        namespace = canonical_namespace(event.account_namespace)
        installation = event.tool_installation_key
        event_time = _utc_datetime(event.event_time)
        now = _utc_datetime(event.observed_at or utc_now())
        active = self._active(event, installation)
        if active is not None and active.account_key == event.account_key:
            last_seen = max(active.last_seen_at or now, now)
            self.connection.execute(
                "UPDATE device_account_binding SET last_seen_at=?, updated_at=? "
                "WHERE binding_key=?",
                (datetime_to_text(last_seen), datetime_to_text(now), active.binding_key),
            )
            return self.get(active.binding_key)
        if active is not None:
            effective_time = max(event_time, active.valid_from)
            self.connection.execute(
                "UPDATE device_account_binding SET valid_to=?, binding_status='closed', "
                "last_seen_at=?, updated_at=? WHERE binding_key=? AND valid_to IS NULL",
                (
                    datetime_to_text(effective_time),
                    datetime_to_text(max(active.last_seen_at or now, now)),
                    datetime_to_text(now),
                    active.binding_key,
                ),
            )
            event_time = effective_time
        binding_key = self.binding_key_for(event, event_time)
        row = DeviceAccountBinding(
            binding_key=binding_key,
            device_key=event.device_key,
            account_key=event.account_key,
            account_namespace=namespace,
            provider=event.provider,
            tool=event.client,
            tool_installation_key=installation,
            valid_from=event_time,
            first_seen_at=now,
            last_seen_at=now,
            source_quality="observed",
            binding_status="active",
        )
        self.connection.execute(
            """INSERT INTO device_account_binding (
                binding_key, device_key, account_key, account_namespace, provider,
                tool, tool_installation_key, valid_from, valid_to, first_seen_at,
                last_seen_at, source_quality, binding_status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?)""",
            (
                row.binding_key,
                row.device_key,
                row.account_key,
                row.account_namespace,
                row.provider,
                row.tool,
                row.tool_installation_key,
                datetime_to_text(row.valid_from),
                datetime_to_text(row.first_seen_at),
                datetime_to_text(row.last_seen_at),
                row.source_quality,
                row.binding_status,
                datetime_to_text(now),
                datetime_to_text(now),
            ),
        )
        return row

    def _active(
        self,
        event: RawAttributeEvent,
        installation: Optional[str],
    ) -> Optional[DeviceAccountBinding]:
        row = self.connection.execute(
            """SELECT binding_key, device_key, account_key, account_namespace,
                      provider, tool, tool_installation_key, valid_from, valid_to,
                      first_seen_at, last_seen_at, source_quality, binding_status
                 FROM device_account_binding
                WHERE device_key=? AND provider=? AND tool=?
                  AND COALESCE(tool_installation_key, '') = COALESCE(?, '')
                  AND binding_status='active' AND valid_to IS NULL
                ORDER BY valid_from DESC LIMIT 1""",
            (event.device_key, event.provider, event.client, installation),
        ).fetchone()
        return _binding_from_row(row) if row is not None else None

    def get(self, binding_key: str) -> Optional[DeviceAccountBinding]:
        row = self.connection.execute(
            """SELECT binding_key, device_key, account_key, account_namespace,
                      provider, tool, tool_installation_key, valid_from, valid_to,
                      first_seen_at, last_seen_at, source_quality, binding_status
                 FROM device_account_binding WHERE binding_key=?""",
            (binding_key,),
        ).fetchone()
        return _binding_from_row(row) if row is not None else None

    def all(self) -> Tuple[DeviceAccountBinding, ...]:
        rows = self.connection.execute(
            """SELECT binding_key, device_key, account_key, account_namespace,
                      provider, tool, tool_installation_key, valid_from, valid_to,
                      first_seen_at, last_seen_at, source_quality, binding_status
                 FROM device_account_binding ORDER BY valid_from, binding_key"""
        ).fetchall()
        return tuple(_binding_from_row(row) for row in rows)


def _normalize_paths(paths: Sequence[Sequence[str]]) -> Tuple[Tuple[str, ...], ...]:
    normalized = []
    for raw_path in paths:
        if not isinstance(raw_path, Sequence) or isinstance(raw_path, (str, bytes)):
            raise ValueError("account path must be a sequence")
        path = tuple(str(part) for part in raw_path)
        if not path or len(path) > 8 or any(not part or len(part) > 64 for part in path):
            raise ValueError("account path is invalid")
        normalized.append(path)
    return tuple(normalized)


def _lookup(mapping: Mapping[str, Any], path: Tuple[str, ...]) -> Tuple[bool, Any]:
    current: Any = mapping
    for key in path:
        if not isinstance(current, Mapping) or key not in current:
            return False, None
        current = current[key]
    return True, current


def _utc_datetime(value: datetime) -> datetime:
    if not isinstance(value, datetime):
        raise ValueError("binding time must be datetime")
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _binding_from_row(row: sqlite3.Row) -> DeviceAccountBinding:
    return DeviceAccountBinding(
        binding_key=row[0],
        device_key=row[1],
        account_key=row[2],
        account_namespace=row[3],
        provider=row[4],
        tool=row[5],
        tool_installation_key=row[6],
        valid_from=text_to_datetime(row[7]),
        valid_to=text_to_datetime(row[8]),
        first_seen_at=text_to_datetime(row[9]),
        last_seen_at=text_to_datetime(row[10]),
        source_quality=row[11],
        binding_status=row[12],
    )
