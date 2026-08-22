"""Encrypted outbox batches and their local retry ledger."""

from __future__ import annotations

import gzip
import hashlib
import hmac
import json
import re
import sqlite3
import zlib
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Mapping, Optional, Sequence, Tuple, Union

from .diagnostics import datetime_to_text, utc_now
from .key_management import (
    AnalysisPrivateKey,
    RecipientKey,
    decrypt_envelope,
    encrypt_envelope,
    parse_envelope,
    serialize_envelope,
)
from .outbox import FORBIDDEN_PAYLOAD_KEYS, OutboxItem
from .contracts import (
    MAX_BATCH_PLAINTEXT_BYTES,
    MAX_COMPRESSED_BATCH_BYTES,
    MAX_EVENT_JSON_BYTES,
    MAX_ENVELOPE_BYTES,
)


BATCH_SCHEMA_VERSION = "encrypted_batch_v1"
BATCH_STATES = ("pending", "sending", "retry", "sent", "conflict", "dead_letter")


class BatchError(ValueError):
    """Raised when a batch is malformed or cannot be persisted safely."""

    def __init__(self, code: str, *, offending: Sequence[OutboxItem] = ()) -> None:
        super().__init__(code)
        self.offending = tuple(offending)


class BatchConflict(BatchError):
    """Raised when one batch ID is associated with different content."""


class BatchTooLarge(BatchError):
    """Raised before an oversized batch can enter the retry ledger."""

    def __init__(self, code: str, *, offending: Sequence[OutboxItem] = ()) -> None:
        super().__init__(code)
        self.offending = tuple(offending)


@dataclass(frozen=True)
class BatchManifest:
    batch_id: str
    payload_hash: str
    event_count: int
    provider_counts: Mapping[str, int]
    collector_version: str
    registry_revisions: Tuple[str, ...]
    created_at: datetime
    key_id: str
    format_version: str = BATCH_SCHEMA_VERSION

    def to_mapping(self) -> Mapping[str, Any]:
        return {
            "format_version": self.format_version,
            "batch_id": self.batch_id,
            "payload_hash": self.payload_hash,
            "event_count": self.event_count,
            "provider_counts": dict(sorted(self.provider_counts.items())),
            "collector_version": self.collector_version,
            "registry_revisions": list(self.registry_revisions),
            "created_at": self.created_at.isoformat(),
            "key_id": self.key_id,
        }


@dataclass(frozen=True)
class EncryptedBatch:
    batch_id: str
    device_branch: str
    payload_hash: str
    ciphertext_hash: str
    manifest_hash: str
    payload_envelope: bytes
    manifest_envelope: bytes
    event_count: int
    item_refs: Tuple[Tuple[str, int, str], ...]
    created_at: datetime


@dataclass(frozen=True)
class BatchLedgerItem:
    batch_id: str
    device_branch: str
    payload_hash: str
    ciphertext_hash: str
    manifest_hash: str
    payload_envelope: bytes
    manifest_envelope: bytes
    event_count: int
    state: str
    attempt_count: int
    last_error_code: Optional[str]
    next_attempt_at: Optional[str]
    created_at: datetime
    updated_at: datetime
    claim_owner: Optional[str] = None
    lease_until: Optional[str] = None
    claim_revision: int = 0


class BatchBuilder:
    """Build deterministic batch identity with randomized ciphertext."""

    def __init__(
        self,
        batch_secret: bytes,
        *,
        collector_version: str = "collector-runtime-v1",
    ) -> None:
        if not batch_secret:
            raise ValueError("batch_secret must not be empty")
        if not collector_version:
            raise ValueError("collector_version must not be empty")
        self.batch_secret = bytes(batch_secret)
        self.collector_version = collector_version

    def build(
        self,
        items: Sequence[OutboxItem],
        recipient: RecipientKey,
        *,
        device_branch: str,
        now: Optional[datetime] = None,
    ) -> EncryptedBatch:
        if not items:
            raise BatchError("cannot build an empty batch")
        _validate_branch(device_branch)
        normalized = tuple(
            sorted(
                items,
                key=lambda item: (
                    item.event_id,
                    item.event_version,
                    item.revision_hash,
                ),
            )
        )
        item_refs = tuple(
            (item.event_id, item.event_version, item.revision_hash)
            for item in normalized
        )
        for item in normalized:
            _validate_outbox_item(item)
        encoded_items = []
        payload_size = 0
        for item in normalized:
            encoded = item.payload_json.encode("utf-8") + b"\n"
            if len(encoded) > MAX_EVENT_JSON_BYTES:
                raise BatchTooLarge("event_json_too_large", offending=(item,))
            payload_size += len(encoded)
            if payload_size > MAX_BATCH_PLAINTEXT_BYTES:
                raise BatchTooLarge("batch_plaintext_too_large")
            encoded_items.append(encoded)
        payload = b"".join(encoded_items)
        payload_hash = hashlib.sha256(payload).hexdigest()
        batch_id = _batch_id(self.batch_secret, device_branch, normalized)
        timestamp = now or utc_now()
        provider_counts = Counter()
        revisions = set()
        for item in normalized:
            decoded = json.loads(item.payload_json)
            provider_counts[str(decoded.get("provider", "unknown"))] += 1
            versions = decoded.get("model_versions", {})
            registry = (
                versions.get("registry_revision")
                if isinstance(versions, Mapping)
                else None
            )
            if isinstance(registry, str) and registry:
                revisions.add(registry)
        manifest = BatchManifest(
            batch_id=batch_id,
            payload_hash=payload_hash,
            event_count=len(normalized),
            provider_counts=dict(provider_counts),
            collector_version=self.collector_version,
            registry_revisions=tuple(sorted(revisions)),
            created_at=timestamp,
            key_id=recipient.key_id,
        )
        compressed = gzip.compress(payload, mtime=0)
        if len(compressed) > MAX_COMPRESSED_BATCH_BYTES:
            raise BatchTooLarge("batch_compressed_too_large")
        payload_envelope = serialize_envelope(
            encrypt_envelope(
                compressed,
                recipient,
                payload_hash=hashlib.sha256(compressed).hexdigest(),
                aad=batch_id.encode("ascii"),
            )
        )
        manifest_plaintext = _canonical_json(manifest.to_mapping())
        manifest_plaintext_hash = hashlib.sha256(manifest_plaintext).hexdigest()
        manifest_envelope = serialize_envelope(
            encrypt_envelope(
                manifest_plaintext,
                recipient,
                payload_hash=manifest_plaintext_hash,
                aad=(batch_id + ":manifest").encode("ascii"),
            )
        )
        if (
            len(payload_envelope) > MAX_ENVELOPE_BYTES
            or len(manifest_envelope) > MAX_ENVELOPE_BYTES
        ):
            raise BatchTooLarge("batch_envelope_too_large")
        return EncryptedBatch(
            batch_id=batch_id,
            device_branch=device_branch,
            payload_hash=payload_hash,
            ciphertext_hash=hashlib.sha256(payload_envelope).hexdigest(),
            manifest_hash=hashlib.sha256(manifest_envelope).hexdigest(),
            payload_envelope=payload_envelope,
            manifest_envelope=manifest_envelope,
            event_count=len(normalized),
            item_refs=item_refs,
            created_at=timestamp,
        )


class BatchStore:
    """Persist ciphertext and receipt state without storing plaintext events."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection

    def ensure_schema(self) -> None:
        required = {
            "transport_batch": {
                "batch_id", "device_branch", "payload_hash", "ciphertext_hash",
                "manifest_hash", "payload_envelope", "manifest_envelope", "event_count",
                "state", "attempt_count", "claim_owner", "lease_until", "claim_revision",
                "next_attempt_at", "created_at", "updated_at",
            },
            "transport_batch_item": {
                "batch_id", "event_id", "event_version", "revision_hash",
            },
            "transport_receipt": {
                "batch_id", "repository", "branch", "payload_hash", "ciphertext_hash",
                "manifest_hash", "remote_revision", "received_at",
            },
        }
        for table, expected in required.items():
            actual = {
                str(row[1])
                for row in self.connection.execute('PRAGMA table_info("%s")' % table)
            }
            if expected - actual:
                raise BatchError("state_schema_missing_transport_column")

    def persist(self, batch: EncryptedBatch) -> BatchLedgerItem:
        self.ensure_schema()
        _validate_encrypted_batch(batch)
        existing = self.get(batch.batch_id)
        if existing is not None:
            if (
                existing.payload_hash != batch.payload_hash
                or existing.ciphertext_hash != batch.ciphertext_hash
                or existing.manifest_hash != batch.manifest_hash
                or existing.device_branch != batch.device_branch
                or existing.payload_envelope != batch.payload_envelope
                or existing.manifest_envelope != batch.manifest_envelope
            ):
                raise BatchConflict("batch content conflict")
            return existing
        now = datetime_to_text(batch.created_at)
        self.connection.execute(
            """INSERT INTO transport_batch (
                batch_id, device_branch, payload_hash, ciphertext_hash,
                manifest_hash, payload_envelope, manifest_envelope, event_count,
                state, attempt_count, last_error_code, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', 0, NULL, ?, ?)""",
            (
                batch.batch_id,
                batch.device_branch,
                batch.payload_hash,
                batch.ciphertext_hash,
                batch.manifest_hash,
                batch.payload_envelope,
                batch.manifest_envelope,
                batch.event_count,
                now,
                now,
            ),
        )
        for event_id, event_version, revision_hash in batch.item_refs:
            self.connection.execute(
                """INSERT INTO transport_batch_item (
                    batch_id, event_id, event_version, revision_hash
                ) VALUES (?, ?, ?, ?)""",
                (batch.batch_id, event_id, event_version, revision_hash),
            )
        return self.get(batch.batch_id)

    def get(self, batch_id: str) -> Optional[BatchLedgerItem]:
        row = self.connection.execute(
            """SELECT batch_id, device_branch, payload_hash, ciphertext_hash,
                      manifest_hash, payload_envelope, manifest_envelope,
                      event_count, state, attempt_count, last_error_code,
                      next_attempt_at, claim_owner, lease_until, claim_revision,
                      created_at, updated_at
                 FROM transport_batch WHERE batch_id=?""",
            (batch_id,),
        ).fetchone()
        return _ledger_from_row(row) if row else None

    def pending(self, limit: int = 10) -> Tuple[BatchLedgerItem, ...]:
        if limit < 1:
            raise ValueError("limit must be positive")
        rows = self.connection.execute(
            """SELECT batch_id, device_branch, payload_hash, ciphertext_hash,
                      manifest_hash, payload_envelope, manifest_envelope,
                      event_count, state, attempt_count, last_error_code,
                      next_attempt_at, claim_owner, lease_until, claim_revision,
                      created_at, updated_at
                 FROM transport_batch
                 WHERE ((state IN ('pending', 'retry')
                         AND (next_attempt_at IS NULL OR next_attempt_at <= ?))
                        OR (state='sending' AND lease_until IS NOT NULL AND lease_until <= ?))
                 ORDER BY created_at LIMIT ?""",
            (datetime_to_text(utc_now()), datetime_to_text(utc_now()), limit),
        ).fetchall()
        return tuple(_ledger_from_row(row) for row in rows)

    def claim(
        self,
        batch_id: str,
        owner: str,
        *,
        lease_seconds: int = 300,
    ) -> Optional[BatchLedgerItem]:
        if not owner or len(owner) > 128:
            raise ValueError("claim owner is invalid")
        if lease_seconds < 1 or lease_seconds > 86400:
            raise ValueError("claim lease is out of range")
        now = utc_now()
        lease_until = now + timedelta(seconds=lease_seconds)
        result = self.connection.execute(
            """UPDATE transport_batch SET state='sending', claim_owner=?,
                lease_until=?, claim_revision=claim_revision+1, updated_at=?
                WHERE batch_id=? AND (
                    state IN ('pending', 'retry')
                    OR (state='sending' AND lease_until IS NOT NULL AND lease_until <= ?)
                )""",
            (
                owner,
                datetime_to_text(lease_until),
                datetime_to_text(now),
                batch_id,
                datetime_to_text(now),
            ),
        )
        if result.rowcount != 1:
            return None
        return self.get(batch_id)

    def item_refs(self, batch_id: str) -> Tuple[Tuple[str, int, str], ...]:
        rows = self.connection.execute(
            """SELECT event_id, event_version, revision_hash
                 FROM transport_batch_item
                 WHERE batch_id=? ORDER BY event_id, event_version, revision_hash""",
            (batch_id,),
        ).fetchall()
        return tuple((row[0], row[1], row[2]) for row in rows)

    def mark_retry(
        self,
        batch_id: str,
        error_code: str,
        *,
        delay_seconds: float = 0,
        owner: Optional[str] = None,
        claim_revision: Optional[int] = None,
    ) -> None:
        _validate_error_code(error_code)
        if delay_seconds < 0 or delay_seconds > 86400:
            raise ValueError("retry delay is out of range")
        retry_at = datetime_to_text(utc_now() + timedelta(seconds=delay_seconds))
        where = "batch_id=? AND state IN ('pending', 'retry', 'sending')"
        params = [error_code, retry_at, datetime_to_text(utc_now()), batch_id]
        if owner is not None:
            where += " AND claim_owner=? AND claim_revision=?"
            params.extend([owner, claim_revision])
        result = self.connection.execute(
            """UPDATE transport_batch SET state='retry', attempt_count=attempt_count+1,
                      last_error_code=?, next_attempt_at=?, claim_owner=NULL,
                      lease_until=NULL, updated_at=? WHERE """ + where,
            tuple(params),
        )
        if result.rowcount != 1:
            raise BatchConflict("batch retry transition conflict")

    def mark_conflict(
        self,
        batch_id: str,
        error_code: str = "batch_hash_conflict",
        *,
        owner: Optional[str] = None,
        claim_revision: Optional[int] = None,
    ) -> None:
        _validate_error_code(error_code)
        where = "batch_id=? AND state IN ('pending', 'retry', 'sending')"
        params = [error_code, datetime_to_text(utc_now()), batch_id]
        if owner is not None:
            where += " AND claim_owner=? AND claim_revision=?"
            params.extend([owner, claim_revision])
        result = self.connection.execute(
            """UPDATE transport_batch SET state='conflict', next_attempt_at=NULL,
                      claim_owner=NULL, lease_until=NULL, last_error_code=?, updated_at=?
                 WHERE """ + where,
            tuple(params),
        )
        if result.rowcount != 1:
            raise BatchConflict("batch conflict transition conflict")

    def mark_dead_letter(
        self,
        batch_id: str,
        error_code: str,
        *,
        owner: Optional[str] = None,
        claim_revision: Optional[int] = None,
    ) -> None:
        _validate_error_code(error_code)
        where = "batch_id=? AND state IN ('pending', 'retry', 'sending')"
        params = [error_code, datetime_to_text(utc_now()), batch_id]
        if owner is not None:
            where += " AND claim_owner=? AND claim_revision=?"
            params.extend([owner, claim_revision])
        result = self.connection.execute(
            """UPDATE transport_batch SET state='dead_letter', next_attempt_at=NULL,
                      claim_owner=NULL, lease_until=NULL, last_error_code=?, updated_at=? WHERE """
            + where,
            tuple(params),
        )
        if result.rowcount != 1:
            raise BatchConflict("batch dead-letter transition conflict")

    def mark_sent(
        self,
        batch_id: str,
        *,
        repository: str,
        branch: str,
        payload_hash: str,
        ciphertext_hash: str,
        manifest_hash: str,
        remote_revision: Optional[str] = None,
        owner: Optional[str] = None,
        claim_revision: Optional[int] = None,
    ) -> None:
        if (
            not repository
            or not branch
            or not _is_sha256(payload_hash)
            or not _is_sha256(ciphertext_hash)
            or not _is_sha256(manifest_hash)
        ):
            raise BatchError("receipt fields are invalid")
        existing = self.get(batch_id)
        if existing is None:
            raise BatchError("batch ledger is missing")
        if (
            existing.payload_hash != payload_hash
            or existing.ciphertext_hash != ciphertext_hash
            or existing.manifest_hash != manifest_hash
            or existing.device_branch != branch
        ):
            raise BatchConflict("receipt hash or branch mismatch")
        if existing.state == "sent":
            return
        if owner is not None and (
            existing.state != "sending"
            or existing.claim_owner != owner
            or existing.claim_revision != claim_revision
        ):
            raise BatchConflict("stale batch receipt")
        now = datetime_to_text(utc_now())
        result = self.connection.execute(
            """UPDATE transport_batch SET state='sent', next_attempt_at=NULL,
                      claim_owner=NULL, lease_until=NULL, last_error_code=NULL, updated_at=?
                 WHERE batch_id=? AND state IN ('pending', 'retry', 'sending')"""
                 + ((" AND claim_owner=? AND claim_revision=?") if owner is not None else ""),
            tuple([now, batch_id] + ([owner, claim_revision] if owner is not None else [])),
        )
        if result.rowcount != 1:
            raise BatchConflict("batch sent transition conflict")
        self.connection.execute(
            """INSERT INTO transport_receipt (
                batch_id, repository, branch, payload_hash, ciphertext_hash,
                manifest_hash, remote_revision, received_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(batch_id) DO UPDATE SET
                repository=excluded.repository, branch=excluded.branch,
                payload_hash=excluded.payload_hash,
                ciphertext_hash=excluded.ciphertext_hash,
                manifest_hash=excluded.manifest_hash,
                remote_revision=excluded.remote_revision,
                received_at=excluded.received_at""",
            (
                batch_id,
                repository,
                branch,
                payload_hash,
                ciphertext_hash,
                manifest_hash,
                remote_revision,
                now,
            ),
        )


def decrypt_batch(
    batch: Union[EncryptedBatch, BatchLedgerItem],
    private_key: AnalysisPrivateKey,
) -> Tuple[Mapping[str, Any], ...]:
    """Analysis-side decrypt and validate the event payload and manifest."""

    if (
        len(batch.payload_envelope) > MAX_ENVELOPE_BYTES
        or len(batch.manifest_envelope) > MAX_ENVELOPE_BYTES
    ):
        raise BatchError("batch envelope exceeds limit")
    payload_envelope = parse_envelope(batch.payload_envelope)
    manifest_envelope = parse_envelope(batch.manifest_envelope)
    compressed = decrypt_envelope(
        payload_envelope,
        private_key,
        aad=batch.batch_id.encode("ascii"),
    )
    manifest_bytes = decrypt_envelope(
        manifest_envelope,
        private_key,
        aad=(batch.batch_id + ":manifest").encode("ascii"),
    )
    if hashlib.sha256(batch.payload_envelope).hexdigest() != batch.ciphertext_hash:
        raise BatchError("batch payload ciphertext hash mismatch")
    if hashlib.sha256(batch.manifest_envelope).hexdigest() != batch.manifest_hash:
        raise BatchError("batch manifest ciphertext hash mismatch")
    try:
        if len(compressed) > MAX_COMPRESSED_BATCH_BYTES:
            raise BatchError("compressed batch exceeds limit")
        payload = _bounded_gzip_decompress(compressed)
        manifest = json.loads(manifest_bytes.decode("utf-8"))
    except (OSError, ValueError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise BatchError("decrypted batch is malformed") from exc
    if len(payload) > MAX_BATCH_PLAINTEXT_BYTES:
        raise BatchError("batch plaintext exceeds limit")
    if hashlib.sha256(payload).hexdigest() != batch.payload_hash:
        raise BatchError("batch payload hash mismatch")
    if not isinstance(manifest, Mapping) or manifest.get("batch_id") != batch.batch_id:
        raise BatchError("batch manifest mismatch")
    if manifest.get("payload_hash") != batch.payload_hash:
        raise BatchError("batch manifest payload mismatch")
    lines = tuple(line for line in payload.splitlines() if line)
    if (
        len(lines) != batch.event_count
        or manifest.get("event_count") != batch.event_count
    ):
        raise BatchError("batch event count mismatch")
    events = []
    for line in lines:
        if len(line) > MAX_EVENT_JSON_BYTES:
            raise BatchError("event exceeds limit")
        try:
            event = json.loads(line.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise BatchError("batch event is malformed") from exc
        if not isinstance(event, Mapping):
            raise BatchError("batch event is not an object")
        _assert_no_forbidden(event)
        events.append(event)
    return tuple(events)


def _validate_outbox_item(item: OutboxItem) -> None:
    if not _is_opaque_key(item.event_id) or item.event_version < 1 or not _is_safe_revision(
        item.revision_hash
    ):
        raise BatchError("outbox identity is invalid", offending=(item,))
    if not _is_sha256(item.payload_hash):
        raise BatchError("outbox payload hash is invalid", offending=(item,))
    if (
        hashlib.sha256(item.payload_json.encode("utf-8")).hexdigest()
        != item.payload_hash
    ):
        raise BatchError("outbox payload hash mismatch", offending=(item,))
    try:
        parsed = json.loads(item.payload_json)
    except (ValueError, json.JSONDecodeError) as exc:
        raise BatchError("outbox payload is malformed", offending=(item,)) from exc
    if not isinstance(parsed, Mapping):
        raise BatchError("outbox payload is not an object", offending=(item,))
    if len(item.payload_json.encode("utf-8")) > MAX_EVENT_JSON_BYTES:
        raise BatchTooLarge("event_json_too_large", offending=(item,))
    try:
        _assert_no_forbidden(parsed)
    except BatchError as exc:
        raise BatchError(str(exc), offending=(item,)) from exc


def _assert_no_forbidden(value: Any) -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if str(key).lower() in FORBIDDEN_PAYLOAD_KEYS:
                raise BatchError("batch contains forbidden field")
            _assert_no_forbidden(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _assert_no_forbidden(item)


def _batch_id(secret: bytes, device_branch: str, items: Sequence[OutboxItem]) -> str:
    material = "\n".join(
        "%s\x1f%d\x1f%s\x1f%s"
        % (item.event_id, item.event_version, item.revision_hash, item.payload_hash)
        for item in items
    )
    digest = hmac.new(
        secret,
        b"batch\x1f"
        + device_branch.encode("ascii")
        + b"\x1f"
        + material.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return "batch-" + digest


def _canonical_json(value: Mapping[str, Any]) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("ascii")


def _validate_branch(value: str) -> None:
    if not isinstance(value, str) or len(value) != 71 or not value.startswith("device-"):
        raise BatchError("device branch is invalid")
    if not all(character in "0123456789abcdef" for character in value[7:]):
        raise BatchError("device branch is invalid")


def _validate_error_code(value: str) -> None:
    if not isinstance(value, str) or not value or len(value) > 80:
        raise BatchError("error code is invalid")
    if not all(character.isalnum() or character in "._:-" for character in value):
        raise BatchError("error code is invalid")


def _is_sha256(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(
        character in "0123456789abcdef" for character in value
    )


def _is_safe_revision(value: Any) -> bool:
    return isinstance(value, str) and bool(
        re.fullmatch(r"(?:hmac:[0-9a-f]{64}|[0-9a-f]{64})", value)
    )


def _is_opaque_key(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 69
        and value.startswith("hmac:")
        and all(character in "0123456789abcdef" for character in value[5:])
    )


def _ledger_from_row(row: Any) -> BatchLedgerItem:
    if row is None:
        raise BatchError("batch row is missing")
    state = row[8]
    if state not in BATCH_STATES:
        raise BatchError("batch state is invalid")
    item = BatchLedgerItem(
        batch_id=row[0],
        device_branch=row[1],
        payload_hash=row[2],
        ciphertext_hash=row[3],
        manifest_hash=row[4],
        payload_envelope=bytes(row[5]),
        manifest_envelope=bytes(row[6]),
        event_count=row[7],
        state=state,
        attempt_count=row[9],
        last_error_code=row[10],
        next_attempt_at=row[11],
        created_at=datetime.fromisoformat(row[15]),
        updated_at=datetime.fromisoformat(row[16]),
        claim_owner=row[12],
        lease_until=row[13],
        claim_revision=int(row[14]),
    )
    _validate_ledger_item(item)
    return item


def _validate_encrypted_batch(batch: EncryptedBatch) -> None:
    _validate_branch(batch.device_branch)
    if not re.fullmatch(r"batch-[0-9a-f]{64}", batch.batch_id):
        raise BatchError("batch id is invalid")
    if batch.event_count < 1 or len(batch.item_refs) != batch.event_count:
        raise BatchError("batch event count is invalid")
    if len(batch.payload_envelope) > MAX_ENVELOPE_BYTES or len(batch.manifest_envelope) > MAX_ENVELOPE_BYTES:
        raise BatchTooLarge("batch_envelope_too_large")
    if not _is_sha256(batch.payload_hash) or not _is_sha256(batch.ciphertext_hash) or not _is_sha256(batch.manifest_hash):
        raise BatchError("batch hash is invalid")
    if hashlib.sha256(batch.payload_envelope).hexdigest() != batch.ciphertext_hash:
        raise BatchError("batch payload ciphertext hash mismatch")
    if hashlib.sha256(batch.manifest_envelope).hexdigest() != batch.manifest_hash:
        raise BatchError("batch manifest ciphertext hash mismatch")
    try:
        parse_envelope(batch.payload_envelope)
        parse_envelope(batch.manifest_envelope)
    except Exception as exc:
        raise BatchError("batch envelope is malformed") from exc
    refs = set()
    for event_id, event_version, revision_hash in batch.item_refs:
        if not _is_opaque_key(event_id) or not _is_safe_revision(revision_hash) or event_version < 1:
            raise BatchError("batch item identity is invalid")
        ref = (event_id, event_version, revision_hash)
        if ref in refs:
            raise BatchError("batch item identity is duplicated")
        refs.add(ref)


def _validate_ledger_item(item: BatchLedgerItem) -> None:
    if item.state not in BATCH_STATES or item.attempt_count < 0 or item.event_count < 1:
        raise BatchError("batch ledger state is invalid")
    _validate_branch(item.device_branch)
    if len(item.payload_envelope) > MAX_ENVELOPE_BYTES or len(item.manifest_envelope) > MAX_ENVELOPE_BYTES:
        raise BatchError("ledger envelope exceeds limit")
    if hashlib.sha256(item.payload_envelope).hexdigest() != item.ciphertext_hash:
        raise BatchError("ledger payload ciphertext hash mismatch")
    if hashlib.sha256(item.manifest_envelope).hexdigest() != item.manifest_hash:
        raise BatchError("ledger manifest ciphertext hash mismatch")
    try:
        parse_envelope(item.payload_envelope)
        parse_envelope(item.manifest_envelope)
    except Exception as exc:
        raise BatchError("ledger envelope is malformed") from exc


def _bounded_gzip_decompress(compressed: bytes) -> bytes:
    if len(compressed) > MAX_COMPRESSED_BATCH_BYTES:
        raise BatchError("compressed batch exceeds limit")
    decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
    output = bytearray()
    try:
        for start in range(0, len(compressed), 65536):
            chunk = compressed[start : start + 65536]
            output.extend(decoder.decompress(chunk, MAX_BATCH_PLAINTEXT_BYTES + 1 - len(output)))
            if len(output) > MAX_BATCH_PLAINTEXT_BYTES or decoder.unconsumed_tail:
                raise BatchError("batch plaintext exceeds limit")
        output.extend(decoder.flush(MAX_BATCH_PLAINTEXT_BYTES + 1 - len(output)))
    except zlib.error as exc:
        raise BatchError("decrypted batch is malformed") from exc
    if len(output) > MAX_BATCH_PLAINTEXT_BYTES or not decoder.eof or decoder.unused_data:
        raise BatchError("batch plaintext exceeds limit")
    return bytes(output)
