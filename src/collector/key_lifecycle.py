"""Analysis-side private-key custody and rotation lifecycle."""

from __future__ import annotations

import datetime as dt
import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional

from .key_management import (
    AnalysisPrivateKey,
    EncryptionError,
    RecipientKey,
    validate_key_id,
)
from .keychain_backend import (  # noqa: F401 (public lifecycle API re-export)
    KEYCHAIN_SERVICE,
    KeychainUnavailable,
    MacOSKeychainStore,
)


DEFAULT_ANALYSIS_MANIFEST = Path(
    "~/Library/Application Support/agy-token-report/analysis-key-manifest.json"
)
MANIFEST_SCHEMA_VERSION = 1
KEY_STATES = ("active", "retired", "revoked")


class KeyLifecycleError(RuntimeError):
    """A key lifecycle operation could not complete safely."""


@dataclass(frozen=True)
class ManagedKey:
    key_id: str
    recipient: str
    state: str
    created_at: str
    retired_at: Optional[str] = None
    revoked_at: Optional[str] = None

    def public_mapping(self) -> Mapping[str, Any]:
        return {
            "key_id": self.key_id,
            "recipient": self.recipient,
            "state": self.state,
            "created_at": self.created_at,
            "retired_at": self.retired_at,
            "revoked_at": self.revoked_at,
        }


class KeyLifecycleManager:
    """Manage public manifest state and analysis-side Keychain material."""

    def __init__(
        self,
        manifest_path: Path = DEFAULT_ANALYSIS_MANIFEST,
        *,
        service: str = KEYCHAIN_SERVICE,
        keychain_path: Optional[Path] = None,
        keychain: Optional[Any] = None,
        clock: Optional[Callable[[], str]] = None,
    ) -> None:
        if not service or "\x00" in service:
            raise KeyLifecycleError("keychain service is invalid")
        self.manifest_path = Path(os.path.abspath(os.path.expanduser(str(manifest_path))))
        self.service = service
        self._clock = clock or _now
        self._keychain = keychain or MacOSKeychainStore(
            service, keychain_path=keychain_path
        )

    def close(self) -> None:
        close = getattr(self._keychain, "close", None)
        if close is not None:
            close()

    def generate(self, key_id: str) -> ManagedKey:
        validate_key_id(key_id)
        manifest = self._read_manifest()
        if key_id in manifest["keys"]:
            raise KeyLifecycleError("key id already exists")
        private, recipient = AnalysisPrivateKey.generate(key_id)
        self._keychain.put(key_id, private.private_key_bytes())
        now = self._clock()
        updated = _clone(manifest)
        previous = updated.get("active_key_id")
        if previous is not None:
            _retire_entry(updated["keys"][previous], now)
        entry = ManagedKey(key_id, recipient.as_string(), "active", now)
        updated["keys"][key_id] = dict(entry.public_mapping())
        updated["active_key_id"] = key_id
        try:
            self._write_manifest(updated)
        except Exception as exc:
            try:
                self._keychain.delete(key_id)
            except Exception:
                pass
            raise KeyLifecycleError("key manifest update failed") from exc
        return entry

    def rotate(self, key_id: str) -> ManagedKey:
        manifest = self._read_manifest()
        active = manifest.get("active_key_id")
        if active is None or manifest["keys"].get(active, {}).get("state") != "active":
            raise KeyLifecycleError("no active key is configured")
        return self.generate(key_id)

    def revoke(self, key_id: str) -> ManagedKey:
        validate_key_id(key_id)
        manifest = self._read_manifest()
        raw = manifest["keys"].get(key_id)
        if raw is None:
            raise KeyLifecycleError("key id is not configured")
        if manifest.get("active_key_id") == key_id:
            raise KeyLifecycleError("active key must be rotated before revocation")
        if raw.get("state") == "revoked":
            return _managed_key(raw)
        updated = _clone(manifest)
        now = self._clock()
        updated["keys"][key_id]["state"] = "revoked"
        updated["keys"][key_id]["revoked_at"] = now
        self._write_manifest(updated)
        try:
            self._keychain.delete(key_id)
        except Exception as exc:
            raise KeyLifecycleError("key revocation cleanup failed") from exc
        return _managed_key(updated["keys"][key_id])

    def load_private_key(self, key_id: str) -> AnalysisPrivateKey:
        validate_key_id(key_id)
        manifest = self._read_manifest()
        raw = manifest["keys"].get(key_id)
        if raw is None or raw.get("state") == "revoked":
            raise KeyLifecycleError("key is not readable")
        value = self._keychain.get(key_id)
        if value is None:
            raise KeyLifecycleError("key is not readable")
        try:
            return AnalysisPrivateKey.from_private_bytes(key_id, value)
        except EncryptionError as exc:
            raise KeyLifecycleError("key is not readable") from exc

    def recipient(self, key_id: Optional[str] = None) -> ManagedKey:
        manifest = self._read_manifest()
        selected = key_id or manifest.get("active_key_id")
        if not isinstance(selected, str):
            raise KeyLifecycleError("no active key is configured")
        raw = manifest["keys"].get(selected)
        if raw is None or raw.get("state") == "revoked":
            raise KeyLifecycleError("key is not readable")
        return _managed_key(raw)

    def status(self) -> Mapping[str, Any]:
        manifest = self._read_manifest()
        keys = [
            _managed_key(value).public_mapping()
            for _, value in sorted(manifest["keys"].items())
        ]
        return {
            "schema_version": MANIFEST_SCHEMA_VERSION,
            "service": self.service,
            "active_key_id": manifest.get("active_key_id"),
            "keys": keys,
        }

    def _read_manifest(self) -> Dict[str, Any]:
        self._ensure_manifest_parent()
        if self.manifest_path.is_symlink():
            raise KeyLifecycleError("key manifest symlink is not allowed")
        if not self.manifest_path.exists():
            return _empty_manifest(self.service)
        if not self.manifest_path.is_file():
            raise KeyLifecycleError("key manifest is invalid")
        mode = stat.S_IMODE(self.manifest_path.stat().st_mode)
        if mode & 0o077:
            raise KeyLifecycleError("key manifest permissions are too broad")
        try:
            raw = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError) as exc:
            raise KeyLifecycleError("key manifest is invalid") from exc
        return _validate_manifest(raw, self.service)

    def _write_manifest(self, manifest: Mapping[str, Any]) -> None:
        self._ensure_manifest_parent()
        payload = (
            json.dumps(manifest, ensure_ascii=True, sort_keys=True, indent=2) + "\n"
        ).encode("utf-8")
        temporary = self.manifest_path.parent / (
            "." + self.manifest_path.name + "." + os.urandom(8).hex()
        )
        descriptor = os.open(
            str(temporary), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
        )
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.manifest_path)
        finally:
            if temporary.exists() or temporary.is_symlink():
                temporary.unlink()

    def _ensure_manifest_parent(self) -> None:
        parent = self.manifest_path.parent
        if parent == parent.parent:
            raise KeyLifecycleError("key manifest path is unsafe")
        if parent.exists() and parent.is_symlink():
            raise KeyLifecycleError("key manifest directory symlink is not allowed")
        existed = parent.exists()
        parent.mkdir(parents=True, exist_ok=True)
        if not existed:
            parent.chmod(0o700)
        if stat.S_IMODE(parent.stat().st_mode) & 0o077:
            raise KeyLifecycleError("key manifest directory permissions are too broad")


def _empty_manifest(service: str) -> Dict[str, Any]:
    return {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "service": service,
        "active_key_id": None,
        "keys": {},
    }


def _validate_manifest(value: Any, service: str) -> Dict[str, Any]:
    if not isinstance(value, Mapping):
        raise KeyLifecycleError("key manifest is invalid")
    if set(value) != {"schema_version", "service", "active_key_id", "keys"}:
        raise KeyLifecycleError("key manifest fields are invalid")
    if value.get("schema_version") != MANIFEST_SCHEMA_VERSION:
        raise KeyLifecycleError("key manifest version is invalid")
    if value.get("service") != service or not isinstance(value.get("keys"), Mapping):
        raise KeyLifecycleError("key manifest service is invalid")
    active = value.get("active_key_id")
    if active is not None:
        try:
            validate_key_id(active)
        except EncryptionError as exc:
            raise KeyLifecycleError("key manifest active key is invalid") from exc
    keys: Dict[str, Dict[str, Any]] = {}
    active_count = 0
    allowed_entry = {
        "key_id", "recipient", "state", "created_at", "retired_at", "revoked_at"
    }
    for key_id, raw in value["keys"].items():
        try:
            validate_key_id(key_id)
        except EncryptionError as exc:
            raise KeyLifecycleError("key manifest key id is invalid") from exc
        if not isinstance(raw, Mapping) or set(raw) != allowed_entry:
            raise KeyLifecycleError("key manifest entry is invalid")
        if raw.get("key_id") != key_id or raw.get("state") not in KEY_STATES:
            raise KeyLifecycleError("key manifest entry is invalid")
        try:
            recipient = RecipientKey.parse(raw["recipient"])
        except (EncryptionError, TypeError) as exc:
            raise KeyLifecycleError("key manifest recipient is invalid") from exc
        if recipient.key_id != key_id:
            raise KeyLifecycleError("key manifest recipient is invalid")
        for field in ("created_at", "retired_at", "revoked_at"):
            timestamp = raw.get(field)
            if timestamp is not None and not isinstance(timestamp, str):
                raise KeyLifecycleError("key manifest timestamp is invalid")
        if raw["state"] == "active":
            active_count += 1
        keys[key_id] = dict(raw)
    if active is None and active_count:
        raise KeyLifecycleError("key manifest active key is invalid")
    if active is not None:
        if active not in keys or keys[active]["state"] != "active":
            raise KeyLifecycleError("key manifest active key is invalid")
        if active_count != 1:
            raise KeyLifecycleError("key manifest has multiple active keys")
    return {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "service": service,
        "active_key_id": active,
        "keys": keys,
    }


def _managed_key(raw: Mapping[str, Any]) -> ManagedKey:
    return ManagedKey(
        key_id=str(raw["key_id"]),
        recipient=str(raw["recipient"]),
        state=str(raw["state"]),
        created_at=str(raw["created_at"]),
        retired_at=raw.get("retired_at"),
        revoked_at=raw.get("revoked_at"),
    )


def _retire_entry(entry: Dict[str, Any], timestamp: str) -> None:
    entry["state"] = "retired"
    entry["retired_at"] = timestamp


def _clone(value: Mapping[str, Any]) -> Dict[str, Any]:
    return json.loads(json.dumps(value))


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()
