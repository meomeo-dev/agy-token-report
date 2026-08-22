"""Transactional local event outbox with explicit safe serialization."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any, Iterator, Mapping, Optional, Sequence, Tuple

from src.models import RawAttributeEvent

from .diagnostics import datetime_to_text, utc_now
from .contracts import MAX_EVENT_JSON_BYTES


FORBIDDEN_PAYLOAD_KEYS = frozenset(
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
        "source_key",
    }
)


class PayloadTooLarge(ValueError):
    """An event exceeds the egress byte boundary and must be quarantined."""


@dataclasses.dataclass(frozen=True)
class OutboxItem:
    event_id: str
    event_version: int
    revision_hash: str
    payload_json: str
    payload_hash: str
    state: str
    attempt_count: int
    next_attempt_at: Optional[str]
    last_error_code: Optional[str]


def _json_safe(value: Any) -> Any:
    if dataclasses.is_dataclass(value):
        return _json_safe(dataclasses.asdict(value))
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    raise TypeError("unsupported payload value: %s" % type(value).__name__)


def _assert_safe_keys(value: Any) -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if str(key).lower() in FORBIDDEN_PAYLOAD_KEYS:
                raise ValueError("forbidden payload field: %s" % key)
            _assert_safe_keys(item)
    elif isinstance(value, (tuple, list)):
        for item in value:
            _assert_safe_keys(item)


def serialize_event(
    event: RawAttributeEvent,
    privacy: Optional[Mapping[str, Any]] = None,
) -> Tuple[str, str]:
    """Serialize only egress-safe event fields; local source locators are omitted."""

    if not _is_opaque_key(event.event_id) or not _is_safe_revision(event.revision_hash):
        raise ValueError("event identity must not be empty")
    if event.event_version < 1:
        raise ValueError("event_version must be positive")
    if not event.provider or not event.client:
        raise ValueError("event provider and client must not be empty")
    if event.account_status not in {
        "identified",
        "missing",
        "invalid",
        "permission_denied",
        "source_unavailable",
        "resolver_unconfigured",
        "secret_unavailable",
        "unknown",
    }:
        raise ValueError("account status is invalid")
    if event.source.source_generation not in (None, "unknown") and not _is_opaque_key(
        event.source.source_generation
    ):
        raise ValueError("source generation must be opaque")
    if not _is_opaque_key(event.device_key):
        raise ValueError("device_key must be opaque")
    for field_name in (
        "account_key",
        "tool_installation_key",
        "binding_key",
        "session_key",
        "turn_key",
        "project_key",
    ):
        value = getattr(event, field_name)
        if value not in (None, "unknown") and not _is_opaque_key(value):
            raise ValueError("non-opaque identity field: %s" % field_name)

    payload = {
        "schema_version": event.model_versions.canonical_schema_version,
        "event_id": event.event_id,
        "event_version": event.event_version,
        "revision_hash": event.revision_hash,
        "event_type": event.event_type,
        "event_time": event.event_time.isoformat(),
        "observed_at": event.observed_at.isoformat(),
        "device_key": event.device_key,
        "provider": event.provider,
        "client": event.client,
        "source": {
            "source_kind": event.source.source_kind,
            "source_schema_version": event.source.source_schema_version,
            "source_generation": event.source.source_generation,
        },
        "observation_mode": event.observation_mode,
        "parser_version": event.parser_version,
        "model_versions": _json_safe(event.model_versions),
        "model_selection_status": event.model_selection_status,
        "account_key": event.account_key,
        "account_namespace": event.account_namespace,
        "account_status": event.account_status,
        "tool_installation_key": event.tool_installation_key,
        "binding_key": event.binding_key,
        "session_key": event.session_key,
        "turn_key": event.turn_key,
        "project_key": event.project_key,
        "model_name": event.model_name,
        "usage": _json_safe(event.usage),
        "cost": _json_safe(event.cost),
        "activity": _json_safe(event.activity),
        "attributes": _json_safe(event.attributes),
        "tool_events": _json_safe(event.tool_events),
    }
    if privacy is not None:
        payload["privacy"] = _json_safe(privacy)
    _assert_safe_keys(payload)
    payload_json = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    if len(payload_json.encode("utf-8")) > MAX_EVENT_JSON_BYTES:
        raise PayloadTooLarge("event_json_too_large")
    return payload_json, hashlib.sha256(payload_json.encode("utf-8")).hexdigest()


def _is_opaque_key(value: Any) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"hmac:[0-9a-f]{64}", value))


def _is_safe_revision(value: Any) -> bool:
    return isinstance(value, str) and bool(
        re.fullmatch(r"(?:hmac:[0-9a-f]{64}|[0-9a-f]{64})", value)
    )


@contextmanager
def transaction(connection: sqlite3.Connection) -> Iterator[None]:
    """Run a state mutation atomically and roll back on every exception."""

    connection.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        connection.rollback()
        raise
    else:
        connection.commit()


class OutboxStore:
    """Idempotent event outbox and attempt ledger."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection

    def enqueue(
        self,
        event: RawAttributeEvent,
        privacy: Optional[Mapping[str, Any]] = None,
    ) -> bool:
        payload_json, payload_hash = serialize_event(event, privacy)
        now = datetime_to_text(utc_now())
        cursor = self.connection.execute(
            """INSERT OR IGNORE INTO event_outbox (
                event_id, event_version, revision_hash, payload_json, payload_hash,
                state, attempt_count, next_attempt_at, last_error_code,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 'pending', 0, NULL, NULL, ?, ?)""",
            (
                event.event_id,
                event.event_version,
                event.revision_hash,
                payload_json,
                payload_hash,
                now,
                now,
            ),
        )
        return cursor.rowcount == 1

    def enqueue_many(
        self,
        events: Sequence[RawAttributeEvent],
        privacy_by_event: Optional[Mapping[str, Mapping[str, Any]]] = None,
    ) -> int:
        inserted = 0
        for event in events:
            privacy = privacy_by_event.get(event.event_id) if privacy_by_event else None
            if self.enqueue(event, privacy):
                inserted += 1
        return inserted

    def next_event_version(self, event_id: str, revision_hash: str) -> int:
        """Return a monotonic revision number for one stable event identity."""

        row = self.connection.execute(
            """SELECT event_version FROM event_outbox
                 WHERE event_id=? AND revision_hash=?
                 ORDER BY event_version DESC LIMIT 1""",
            (event_id, revision_hash),
        ).fetchone()
        if row is not None:
            return int(row[0])
        row = self.connection.execute(
            """SELECT COALESCE(MAX(event_version), 0) AS version
                 FROM event_outbox WHERE event_id=?""",
            (event_id,),
        ).fetchone()
        return int(row["version"]) + 1

    def pending(self, limit: int = 100) -> Tuple[OutboxItem, ...]:
        if limit < 1:
            raise ValueError("limit must be positive")
        rows = self.connection.execute(
            """SELECT event_id, event_version, revision_hash, payload_json,
                payload_hash, state, attempt_count, next_attempt_at,
                last_error_code
                FROM event_outbox
                WHERE state IN ('pending', 'retry')
                  AND (next_attempt_at IS NULL OR next_attempt_at <= ?)
                  AND NOT EXISTS (
                    SELECT 1 FROM transport_batch_item item
                    JOIN transport_batch batch ON batch.batch_id = item.batch_id
                    WHERE item.event_id = event_outbox.event_id
                      AND item.event_version = event_outbox.event_version
                      AND item.revision_hash = event_outbox.revision_hash
                      AND batch.state IN ('pending', 'retry')
                  )
                ORDER BY created_at LIMIT ?""",
            (datetime_to_text(utc_now()), limit),
        ).fetchall()
        return tuple(
            OutboxItem(
                event_id=row["event_id"],
                event_version=row["event_version"],
                revision_hash=row["revision_hash"],
                payload_json=row["payload_json"],
                payload_hash=row["payload_hash"],
                state=row["state"],
                attempt_count=row["attempt_count"],
                next_attempt_at=row["next_attempt_at"],
                last_error_code=row["last_error_code"],
            )
            for row in rows
        )

    def mark_sent(self, item: OutboxItem) -> None:
        result = self.connection.execute(
            """UPDATE event_outbox SET state='sent', next_attempt_at=NULL, updated_at=?
                WHERE event_id=? AND event_version=? AND revision_hash=?
                  AND state IN ('pending', 'retry')""",
            (
                datetime_to_text(utc_now()),
                item.event_id,
                item.event_version,
                item.revision_hash,
            ),
        )
        if result.rowcount != 1:
            raise RuntimeError("outbox_sent_transition_conflict")

    def mark_retry(
        self,
        item: OutboxItem,
        error_code: str,
        *,
        delay_seconds: float = 0,
    ) -> None:
        if not error_code or len(error_code) > 80:
            raise ValueError("error_code must be a short non-empty code")
        if delay_seconds < 0 or delay_seconds > 86400:
            raise ValueError("retry delay is out of range")
        retry_at = utc_now() + timedelta(seconds=delay_seconds)
        result = self.connection.execute(
            """UPDATE event_outbox SET state='retry', attempt_count=attempt_count+1,
                last_error_code=?, next_attempt_at=?, updated_at=?
                WHERE event_id=? AND event_version=? AND revision_hash=?
                  AND state IN ('pending', 'retry')""",
            (
                error_code,
                datetime_to_text(retry_at),
                datetime_to_text(utc_now()),
                item.event_id,
                item.event_version,
                item.revision_hash,
            ),
        )
        if result.rowcount != 1:
            raise RuntimeError("outbox_retry_transition_conflict")

    def mark_dead_letter(self, item: OutboxItem, error_code: str) -> None:
        if not error_code or len(error_code) > 80:
            raise ValueError("error_code must be a short non-empty code")
        result = self.connection.execute(
            """UPDATE event_outbox SET state='dead_letter',
                next_attempt_at=NULL, last_error_code=?, updated_at=?
                WHERE event_id=? AND event_version=? AND revision_hash=?
                  AND state IN ('pending', 'retry', 'sending')""",
            (
                error_code,
                datetime_to_text(utc_now()),
                item.event_id,
                item.event_version,
                item.revision_hash,
            ),
        )
        if result.rowcount != 1:
            raise RuntimeError("outbox_dead_letter_transition_conflict")

    def pending_count(self) -> int:
        row = self.connection.execute(
            "SELECT COUNT(*) AS count FROM event_outbox WHERE state IN ('pending', 'retry')"
        ).fetchone()
        return int(row["count"])
