"""Durable source cursors and local state database setup."""

from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence, Tuple, Union

from src.models import SourceCursor

from .diagnostics import datetime_to_text, text_to_datetime, utc_now


StatePath = Union[str, Path]
STATE_SCHEMA_VERSION = 9


class StateMigrationError(RuntimeError):
    """The local state database cannot be opened or migrated safely."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class CursorConflictError(RuntimeError):
    """A stale process attempted to overwrite a newer cursor."""


@dataclass(frozen=True)
class QuarantineRecord:
    quarantine_key: str
    provider: str
    source_key: str
    source_generation: str
    position: Mapping[str, Any]
    reason_code: str
    event_id_hash: Optional[str]
    state: str


_STATE_TABLES = (
    "source_cursor",
    "event_outbox",
    "quarantine_event",
    "collection_run",
    "scheduler_config",
    "scheduler_tick",
    "scheduler_provider_status",
    "transport_batch",
    "transport_batch_item",
    "transport_receipt",
    "device_account_binding",
)


def derive_cursor_key(
    secret: bytes,
    device_key: str,
    tool_installation_key: Optional[str],
    source_key: str,
    source_generation: str,
) -> str:
    """Derive an opaque cursor key without parser or model versions."""

    if not secret:
        raise ValueError("secret must not be empty")
    canonical_device_key = derive_device_key(secret, device_key)
    canonical_tool_installation_key = (
        "unknown"
        if not tool_installation_key
        else (
            tool_installation_key
            if _is_registered_opaque(tool_installation_key)
            else derive_opaque_key(secret, "tool-installation", tool_installation_key)
        )
    )
    parts = (
        canonical_device_key,
        canonical_tool_installation_key,
        source_key,
        source_generation,
    )
    message = "\x1f".join(parts).encode("utf-8")
    digest = hmac.new(secret, message, hashlib.sha256).hexdigest()
    return "cursor:" + digest


def derive_opaque_key(secret: bytes, namespace: str, value: str) -> str:
    """Derive a stable local diagnostic key without retaining a source value."""

    if not secret:
        raise ValueError("secret must not be empty")
    if not namespace or not value:
        raise ValueError("namespace and value must not be empty")
    message = (namespace + "\x1f" + value).encode("utf-8")
    digest = hmac.new(secret, message, hashlib.sha256).hexdigest()
    return "hmac:" + digest


def derive_device_key(secret: bytes, configured_key: str) -> str:
    """Return the only device identity representation allowed to leave a device.

    Installers may migrate an older human-readable setting, but the value stored in
    events is always derived with the installation secret.  A correctly formatted
    registered key remains stable across restarts and is not double-hashed.
    """

    if not secret or not isinstance(configured_key, str) or not configured_key:
        raise ValueError("device key inputs must not be empty")
    if len(configured_key) == 69 and configured_key.startswith("hmac:"):
        digest = configured_key[5:]
        if all(character in "0123456789abcdef" for character in digest):
            return configured_key
    return derive_opaque_key(secret, "device", configured_key)


def _is_registered_opaque(value: str) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 69
        and value.startswith("hmac:")
        and all(character in "0123456789abcdef" for character in value[5:])
    )


def derive_quarantine_key(
    secret: bytes,
    provider: str,
    source_key: str,
    source_generation: str,
    position: Mapping[str, Any],
    event_identity: Optional[str] = None,
) -> str:
    """Derive a stable quarantine identity without retaining source content."""

    if not provider or not source_key or not source_generation:
        raise ValueError("quarantine identity inputs must not be empty")
    material = {
        "provider": provider,
        "source_key": source_key,
        "source_generation": source_generation,
        # Event identity is preferred when available so a rejected record keeps
        # one fact even if a later probe changes the batch window.
        "position": None if event_identity else _canonical_position(position),
        "event": event_identity or "unknown",
    }
    digest = hmac.new(
        secret,
        b"quarantine\x1f"
        + json.dumps(material, sort_keys=True, separators=(",", ":")).encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return "quarantine:" + digest


def validate_position_window(
    current: Optional[Mapping[str, Any]],
    next_position: Mapping[str, Any],
    upper_bound: Mapping[str, Any],
) -> None:
    """Validate a numeric lexicographic cursor window before committing it."""

    if not isinstance(next_position, Mapping) or not next_position:
        raise ValueError("next position must be a non-empty mapping")
    if not isinstance(upper_bound, Mapping) or not upper_bound:
        raise ValueError("position upper bound must be a non-empty mapping")
    keys = tuple(sorted(next_position))
    if tuple(sorted(upper_bound)) != keys:
        raise ValueError("position keys do not match upper bound")
    current = current or {}
    if set(current) - set(keys):
        raise ValueError("current position contains unknown keys")
    allow_sentinel = any(
        value == -1
        for value in tuple(next_position.values()) + tuple(upper_bound.values())
    )
    next_values = _position_tuple(next_position, keys, allow_sentinel=allow_sentinel)
    upper_values = _position_tuple(upper_bound, keys, allow_sentinel=allow_sentinel)
    current_values = _position_tuple(
        {key: current.get(key, -1 if allow_sentinel else 0) for key in keys},
        keys,
        allow_sentinel=allow_sentinel,
    )
    if next_values < current_values:
        raise ValueError("cursor position moved backwards")
    if next_values > upper_values:
        raise ValueError("cursor position exceeds source upper bound")


def _position_tuple(
    position: Mapping[str, Any],
    keys: Sequence[str],
    *,
    allow_sentinel: bool = False,
) -> Tuple[int, ...]:
    values = []
    for key in keys:
        value = position.get(key)
        minimum = -1 if allow_sentinel else 0
        if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
            raise ValueError("cursor position must contain non-negative integers")
        values.append(value)
    return tuple(values)


def _canonical_position(position: Mapping[str, Any]) -> Mapping[str, Any]:
    if not isinstance(position, Mapping):
        raise ValueError("position must be a mapping")
    # Position values are intentionally restricted to integers.  This prevents
    # a diagnostic identity from becoming an unbounded source-data container.
    keys = tuple(sorted(position))
    _position_tuple(position, keys, allow_sentinel=any(value == -1 for value in position.values()))
    return {str(key): int(position[key]) for key in keys}


def open_state_database(path: StatePath) -> sqlite3.Connection:
    """Open a local SQLite state database and initialize all runtime tables."""

    path_value = str(path)
    if path_value != ":memory:":
        path_value = str(Path(path_value).expanduser())
        Path(path_value).parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path_value, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    if path_value != ":memory:":
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA synchronous = NORMAL")
    initialize_schema(connection)
    return connection


def initialize_schema(connection: sqlite3.Connection) -> None:
    current_version = connection.execute("PRAGMA user_version").fetchone()[0]
    if current_version > STATE_SCHEMA_VERSION:
        raise StateMigrationError("state_schema_newer_than_runtime")
    migrations = {
        1: _migration_1_create_tables,
        2: _migration_2_quarantine,
        3: _migration_3_transport_receipt,
        4: _migration_4_indexes,
        5: _migration_5_cursor_cas,
        6: _migration_6_batch_claim,
        7: _migration_7_account_binding,
        8: _migration_8_account_binding_active_index,
        9: _migration_9_account_binding_scope_index,
    }
    for target in range(current_version + 1, STATE_SCHEMA_VERSION + 1):
        try:
            connection.execute("BEGIN IMMEDIATE")
            migrations[target](connection)
            _validate_schema(
                connection,
                require_indexes=target >= 4,
                require_cursor_revision=target >= 5,
                require_claim_columns=target >= 6,
                require_binding_columns=target >= 7,
            )
            connection.execute("PRAGMA user_version = %d" % target)
            connection.commit()
        except (sqlite3.Error, ValueError, StateMigrationError) as exc:
            connection.rollback()
            if isinstance(exc, StateMigrationError):
                raise
            raise StateMigrationError("state_schema_migration_failed") from exc
    try:
        _validate_schema(
            connection,
            require_indexes=True,
            require_cursor_revision=True,
            require_claim_columns=True,
            require_binding_columns=True,
        )
    except (sqlite3.Error, ValueError, StateMigrationError) as exc:
        if isinstance(exc, StateMigrationError):
            raise
        raise StateMigrationError("state_schema_validation_failed") from exc


def _migration_1_create_tables(connection: sqlite3.Connection) -> None:
    _execute_ddl(
        connection,
        """
        CREATE TABLE IF NOT EXISTS source_cursor (
            cursor_key TEXT PRIMARY KEY,
            provider TEXT NOT NULL,
            source_key TEXT NOT NULL,
            source_generation TEXT NOT NULL,
            fingerprint_digest TEXT,
            position_json TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS event_outbox (
            event_id TEXT NOT NULL,
            event_version INTEGER NOT NULL,
            revision_hash TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            payload_hash TEXT NOT NULL,
            state TEXT NOT NULL,
            attempt_count INTEGER NOT NULL DEFAULT 0,
            next_attempt_at TEXT,
            last_error_code TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (event_id, event_version, revision_hash)
        );
        CREATE TABLE IF NOT EXISTS quarantine_event (
            quarantine_key TEXT PRIMARY KEY,
            provider TEXT NOT NULL,
            source_key TEXT NOT NULL,
            source_generation TEXT NOT NULL,
            position_json TEXT NOT NULL,
            reason_code TEXT NOT NULL,
            event_id_hash TEXT,
            diagnostic_json TEXT NOT NULL DEFAULT '{}',
            state TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS collection_run (
            run_id TEXT PRIMARY KEY,
            provider TEXT NOT NULL,
            source_key TEXT,
            status TEXT NOT NULL,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            discovered_count INTEGER NOT NULL,
            parsed_count INTEGER NOT NULL,
            accepted_count INTEGER NOT NULL,
            rejected_count INTEGER NOT NULL,
            error_count INTEGER NOT NULL,
            diagnostic_codes TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS scheduler_config (
            singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
            enabled INTEGER NOT NULL,
            backend TEXT NOT NULL,
            interval_seconds INTEGER NOT NULL,
            max_jitter_seconds INTEGER NOT NULL,
            collector_version TEXT NOT NULL,
            managed_executable_version TEXT
        );
        CREATE TABLE IF NOT EXISTS scheduler_tick (
            tick_id TEXT PRIMARY KEY,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            status TEXT NOT NULL,
            jitter_seconds INTEGER NOT NULL,
            provider_count INTEGER NOT NULL,
            accepted_count INTEGER NOT NULL,
            error_count INTEGER NOT NULL,
            diagnostic_codes TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS scheduler_provider_status (
            provider TEXT PRIMARY KEY,
            last_run_at TEXT,
            last_success_at TEXT,
            last_error_code TEXT,
            accepted_count INTEGER NOT NULL DEFAULT 0,
            error_count INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS transport_batch (
            batch_id TEXT PRIMARY KEY,
            device_branch TEXT NOT NULL,
            payload_hash TEXT NOT NULL,
            ciphertext_hash TEXT NOT NULL,
            manifest_hash TEXT NOT NULL,
            payload_envelope BLOB NOT NULL,
            manifest_envelope BLOB NOT NULL,
            event_count INTEGER NOT NULL,
            state TEXT NOT NULL,
            attempt_count INTEGER NOT NULL DEFAULT 0,
            last_error_code TEXT,
            next_attempt_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS transport_batch_item (
            batch_id TEXT NOT NULL,
            event_id TEXT NOT NULL,
            event_version INTEGER NOT NULL,
            revision_hash TEXT NOT NULL,
            PRIMARY KEY (batch_id, event_id, event_version, revision_hash),
            FOREIGN KEY (batch_id) REFERENCES transport_batch(batch_id)
        );
        CREATE TABLE IF NOT EXISTS transport_receipt (
            batch_id TEXT PRIMARY KEY,
            repository TEXT NOT NULL,
            branch TEXT NOT NULL,
            payload_hash TEXT NOT NULL,
            ciphertext_hash TEXT NOT NULL,
            manifest_hash TEXT NOT NULL,
            remote_revision TEXT,
            received_at TEXT NOT NULL
        );
        """
    )


def _execute_ddl(connection: sqlite3.Connection, script: str) -> None:
    """Execute migration DDL without sqlite3.executescript auto-committing."""

    for statement in script.split(";"):
        statement = statement.strip()
        if statement:
            connection.execute(statement)


def _migration_2_quarantine(connection: sqlite3.Connection) -> None:
    _migration_1_create_tables(connection)
    _ensure_column(connection, "quarantine_event", "diagnostic_json", "TEXT NOT NULL DEFAULT '{}'")


def _migration_3_transport_receipt(connection: sqlite3.Connection) -> None:
    _migration_1_create_tables(connection)
    _ensure_column(connection, "transport_batch", "next_attempt_at", "TEXT")
    _ensure_column(connection, "transport_receipt", "ciphertext_hash", "TEXT NOT NULL DEFAULT ''")
    _ensure_column(connection, "transport_receipt", "manifest_hash", "TEXT NOT NULL DEFAULT ''")
    _validate_required_columns(
        connection,
        "transport_receipt",
        ("batch_id", "payload_hash", "ciphertext_hash", "manifest_hash"),
    )


def _migration_4_indexes(connection: sqlite3.Connection) -> None:
    _migration_1_create_tables(connection)
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_event_outbox_state "
        "ON event_outbox(state, next_attempt_at, created_at)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_transport_batch_state "
        "ON transport_batch(state, next_attempt_at, created_at)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_quarantine_source "
        "ON quarantine_event(provider, source_key, source_generation)"
    )


def _migration_5_cursor_cas(connection: sqlite3.Connection) -> None:
    _migration_1_create_tables(connection)
    _ensure_column(
        connection,
        "source_cursor",
        "cursor_revision",
        "INTEGER NOT NULL DEFAULT 0",
    )


def _migration_6_batch_claim(connection: sqlite3.Connection) -> None:
    _migration_1_create_tables(connection)
    _ensure_column(connection, "transport_batch", "claim_owner", "TEXT")
    _ensure_column(connection, "transport_batch", "lease_until", "TEXT")
    _ensure_column(
        connection,
        "transport_batch",
        "claim_revision",
        "INTEGER NOT NULL DEFAULT 0",
    )


def _migration_7_account_binding(connection: sqlite3.Connection) -> None:
    _migration_1_create_tables(connection)
    _execute_ddl(
        connection,
        """
        CREATE TABLE IF NOT EXISTS device_account_binding (
            binding_key TEXT PRIMARY KEY,
            device_key TEXT NOT NULL,
            account_key TEXT NOT NULL,
            account_namespace TEXT NOT NULL,
            provider TEXT NOT NULL,
            tool TEXT NOT NULL,
            tool_installation_key TEXT,
            valid_from TEXT NOT NULL,
            valid_to TEXT,
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            source_quality TEXT NOT NULL,
            binding_status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            CHECK (binding_status IN ('active', 'closed', 'unknown')),
            CHECK (source_quality IN ('observed', 'configured', 'unknown'))
        );
        CREATE INDEX IF NOT EXISTS idx_device_account_binding_scope
            ON device_account_binding(
                device_key, provider, tool, tool_installation_key,
                account_namespace, valid_to, valid_from
            );
        DROP INDEX IF EXISTS ux_device_account_binding_active;
        CREATE UNIQUE INDEX ux_device_account_binding_active
            ON device_account_binding(
                device_key, provider, tool, COALESCE(tool_installation_key, '')
            ) WHERE valid_to IS NULL AND binding_status = 'active';
        """,
    )


def _migration_8_account_binding_active_index(connection: sqlite3.Connection) -> None:
    _migration_7_account_binding(connection)
    connection.execute("DROP INDEX IF EXISTS ux_device_account_binding_active")
    connection.execute(
        """CREATE UNIQUE INDEX ux_device_account_binding_active
           ON device_account_binding(
               device_key, provider, tool, COALESCE(tool_installation_key, '')
           ) WHERE valid_to IS NULL AND binding_status = 'active'"""
    )


def _migration_9_account_binding_scope_index(connection: sqlite3.Connection) -> None:
    _migration_7_account_binding(connection)
    connection.execute("DROP INDEX IF EXISTS ux_device_account_binding_active")
    connection.execute(
        """CREATE UNIQUE INDEX ux_device_account_binding_active
           ON device_account_binding(
               device_key, provider, tool, COALESCE(tool_installation_key, '')
           ) WHERE valid_to IS NULL AND binding_status = 'active'"""
    )


def _ensure_column(
    connection: sqlite3.Connection,
    table: str,
    column: str,
    declaration: str,
) -> None:
    columns = {
        str(row[1])
        for row in connection.execute('PRAGMA table_info("%s")' % table).fetchall()
    }
    if column not in columns:
        connection.execute(
            'ALTER TABLE "%s" ADD COLUMN "%s" %s' % (table, column, declaration)
        )


def _validate_schema(
    connection: sqlite3.Connection,
    *,
    require_indexes: bool = True,
    require_cursor_revision: bool = True,
    require_claim_columns: bool = True,
    require_binding_columns: bool = True,
) -> None:
    existing = {
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    required_tables = set(_STATE_TABLES)
    if not require_binding_columns:
        required_tables.discard("device_account_binding")
    if required_tables - existing:
        raise StateMigrationError("state_schema_missing_table")
    required = {
        "source_cursor": (
            "cursor_key", "provider", "source_key", "source_generation",
            "fingerprint_digest", "position_json", "updated_at",
        ),
        "event_outbox": (
            "event_id", "event_version", "revision_hash", "payload_json",
            "payload_hash", "state", "attempt_count", "updated_at",
        ),
        "quarantine_event": (
            "quarantine_key", "provider", "source_key", "source_generation",
            "position_json", "reason_code", "diagnostic_json", "state",
        ),
        "transport_receipt": (
            "batch_id", "repository", "branch", "payload_hash",
            "ciphertext_hash", "manifest_hash", "received_at",
        ),
    }
    if require_cursor_revision:
        required["source_cursor"] = required["source_cursor"] + ("cursor_revision",)
    if require_claim_columns:
        required["transport_batch"] = (
            "batch_id", "device_branch", "payload_hash", "ciphertext_hash",
            "manifest_hash", "payload_envelope", "manifest_envelope", "event_count",
            "state", "attempt_count", "claim_owner", "lease_until", "claim_revision",
            "updated_at",
        )
    if require_binding_columns:
        required["device_account_binding"] = (
            "binding_key", "device_key", "account_key", "account_namespace",
            "provider", "tool", "tool_installation_key", "valid_from",
            "valid_to", "first_seen_at", "last_seen_at", "source_quality",
            "binding_status", "created_at", "updated_at",
        )
    for table, columns in required.items():
        _validate_required_columns(connection, table, columns)
    if require_indexes:
        indexes = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            ).fetchall()
        }
        required_indexes = {
            "idx_event_outbox_state",
            "idx_transport_batch_state",
            "idx_quarantine_source",
        }
        if require_binding_columns:
            required_indexes.add("idx_device_account_binding_scope")
            required_indexes.add("ux_device_account_binding_active")
        if required_indexes - indexes:
            raise StateMigrationError("state_schema_missing_index")
    _validate_schema_constraints(connection, require_binding_columns=require_binding_columns)


def _validate_required_columns(
    connection: sqlite3.Connection,
    table: str,
    required: tuple,
) -> None:
    rows = connection.execute('PRAGMA table_info("%s")' % table).fetchall()
    columns = {str(row[1]) for row in rows}
    missing = set(required).difference(columns)
    if missing:
        raise StateMigrationError("state_schema_missing_column")


def _validate_schema_constraints(
    connection: sqlite3.Connection,
    *,
    require_binding_columns: bool,
) -> None:
    primary_keys = {
        "source_cursor": ("cursor_key",),
        "event_outbox": ("event_id", "event_version", "revision_hash"),
        "quarantine_event": ("quarantine_key",),
        "transport_batch": ("batch_id",),
        "transport_batch_item": (
            "batch_id", "event_id", "event_version", "revision_hash"
        ),
        "transport_receipt": ("batch_id",),
    }
    if require_binding_columns:
        primary_keys["device_account_binding"] = ("binding_key",)
    for table, expected in primary_keys.items():
        rows = connection.execute('PRAGMA table_info("%s")' % table).fetchall()
        positions = {str(row[1]): int(row[5]) for row in rows if int(row[5]) > 0}
        actual = tuple(name for name, _ in sorted(positions.items(), key=lambda item: item[1]))
        if actual != expected:
            raise StateMigrationError("state_schema_primary_key_mismatch")
    foreign_keys = connection.execute(
        'PRAGMA foreign_key_list("transport_batch_item")'
    ).fetchall()
    if not any(str(row[2]) == "transport_batch" for row in foreign_keys):
        raise StateMigrationError("state_schema_foreign_key_missing")


class CursorStore:
    """Read and write source positions on a caller-controlled transaction."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection

    def get(self, cursor_key: str) -> Optional[SourceCursor]:
        row = self.connection.execute(
            """SELECT cursor_key, provider, source_key, source_generation,
                fingerprint_digest, position_json, updated_at
                FROM source_cursor WHERE cursor_key = ?""",
            (cursor_key,),
        ).fetchone()
        if row is None:
            return None
        return SourceCursor(
            cursor_key=row["cursor_key"],
            provider=row["provider"],
            source_key=row["source_key"],
            source_generation=row["source_generation"],
            position=json.loads(row["position_json"]),
            fingerprint_digest=row["fingerprint_digest"],
            updated_at=text_to_datetime(row["updated_at"]),
        )

    def save(self, cursor: SourceCursor) -> None:
        updated_at = cursor.updated_at or utc_now()
        encoded_position = json.dumps(
            _canonical_position(cursor.position),
            sort_keys=True,
            separators=(",", ":"),
        )
        if len(encoded_position.encode("utf-8")) > 8192:
            raise ValueError("cursor position is too large")
        for _attempt in range(3):
            existing = self.get(cursor.cursor_key)
            if existing is None:
                result = self.connection.execute(
                    """INSERT INTO source_cursor (
                        cursor_key, provider, source_key, source_generation,
                        fingerprint_digest, position_json, cursor_revision, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 0, ?) ON CONFLICT(cursor_key) DO NOTHING""",
                    (
                        cursor.cursor_key,
                        cursor.provider,
                        cursor.source_key,
                        cursor.source_generation,
                        cursor.fingerprint_digest,
                        encoded_position,
                        datetime_to_text(updated_at),
                    ),
                )
                if result.rowcount == 1:
                    return
                continue
            if existing.source_generation != cursor.source_generation:
                raise CursorConflictError("cursor generation conflict")
            try:
                validate_position_window(
                    existing.position,
                    cursor.position,
                    cursor.position,
                )
            except ValueError as exc:
                raise CursorConflictError("cursor position moved backwards") from exc
            existing_position = json.dumps(
                _canonical_position(existing.position),
                sort_keys=True,
                separators=(",", ":"),
            )
            result = self.connection.execute(
                """UPDATE source_cursor SET provider=?, source_key=?,
                    fingerprint_digest=?, position_json=?, cursor_revision=cursor_revision+1,
                    updated_at=? WHERE cursor_key=? AND source_generation=?
                    AND position_json=?""",
                (
                    cursor.provider,
                    cursor.source_key,
                    cursor.fingerprint_digest,
                    encoded_position,
                    datetime_to_text(updated_at),
                    cursor.cursor_key,
                    cursor.source_generation,
                    existing_position,
                ),
            )
            if result.rowcount == 1:
                return
        latest = self.get(cursor.cursor_key)
        if latest is not None:
            try:
                validate_position_window(latest.position, cursor.position, cursor.position)
            except ValueError as exc:
                raise CursorConflictError("cursor update lost race") from exc
        raise CursorConflictError("cursor update lost race")


class QuarantineStore:
    """Idempotent, content-free terminal facts for rejected source records."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection

    def record(
        self,
        record: QuarantineRecord,
        *,
        diagnostic: Optional[Mapping[str, Any]] = None,
    ) -> bool:
        if record.state not in ("open", "resolved", "discarded", "manual_review"):
            raise ValueError("invalid quarantine state")
        if not _is_opaque_value(record.source_key):
            raise ValueError("quarantine source key must be opaque")
        if record.event_id_hash is not None and not _is_opaque_value(record.event_id_hash):
            raise ValueError("quarantine event key must be opaque")
        position = _canonical_position(record.position)
        safe_diagnostic = _safe_diagnostic(diagnostic or {})
        diagnostic_json = json.dumps(
            safe_diagnostic, sort_keys=True, separators=(",", ":")
        )
        if len(diagnostic_json.encode("utf-8")) > 4096:
            raise ValueError("quarantine diagnostic is too large")
        now = datetime_to_text(utc_now())
        existing = self.get(record.quarantine_key)
        if existing is not None:
            if (
                existing.provider != record.provider
                or existing.source_key != record.source_key
                or existing.source_generation != record.source_generation
                or existing.position != position
                or existing.reason_code != record.reason_code
                or existing.event_id_hash != record.event_id_hash
            ):
                raise CursorConflictError("quarantine identity conflict")
            if existing.state == record.state:
                return False
            self.transition(record.quarantine_key, existing.state, record.state)
            return True
        result = self.connection.execute(
            """INSERT OR IGNORE INTO quarantine_event (
                quarantine_key, provider, source_key, source_generation,
                position_json, reason_code, event_id_hash, diagnostic_json,
                state, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                record.quarantine_key,
                record.provider,
                record.source_key,
                record.source_generation,
                json.dumps(position, sort_keys=True, separators=(",", ":")),
                record.reason_code,
                record.event_id_hash,
                diagnostic_json,
                record.state,
                now,
                now,
            ),
        )
        return result.rowcount == 1

    def get(self, quarantine_key: str) -> Optional[QuarantineRecord]:
        row = self.connection.execute(
            """SELECT quarantine_key, provider, source_key, source_generation,
                position_json, reason_code, event_id_hash, state
                FROM quarantine_event WHERE quarantine_key=?""",
            (quarantine_key,),
        ).fetchone()
        if row is None:
            return None
        return QuarantineRecord(
            quarantine_key=row["quarantine_key"],
            provider=row["provider"],
            source_key=row["source_key"],
            source_generation=row["source_generation"],
            position=json.loads(row["position_json"]),
            reason_code=row["reason_code"],
            event_id_hash=row["event_id_hash"],
            state=row["state"],
        )

    def transition(self, quarantine_key: str, expected_state: str, new_state: str) -> None:
        allowed = {
            "open": {"manual_review", "resolved", "discarded"},
            "manual_review": {"open", "resolved", "discarded"},
            "resolved": set(),
            "discarded": set(),
        }
        if new_state not in allowed.get(expected_state, set()):
            raise ValueError("invalid quarantine state transition")
        result = self.connection.execute(
            """UPDATE quarantine_event SET state=?, updated_at=?
                WHERE quarantine_key=? AND state=?""",
            (
                new_state,
                datetime_to_text(utc_now()),
                quarantine_key,
                expected_state,
            ),
        )
        if result.rowcount != 1:
            raise CursorConflictError("quarantine state transition conflict")

    def count(self, state: Optional[str] = None) -> int:
        if state is None:
            row = self.connection.execute(
                "SELECT COUNT(*) AS count FROM quarantine_event"
            ).fetchone()
        else:
            row = self.connection.execute(
                "SELECT COUNT(*) AS count FROM quarantine_event WHERE state=?",
                (state,),
            ).fetchone()
        return int(row["count"])


def _safe_diagnostic(value: Mapping[str, Any]) -> Mapping[str, str]:
    if not isinstance(value, Mapping):
        raise ValueError("quarantine diagnostic must be a mapping")
    allowed = {"reason", "code", "status", "count", "record_index", "position"}
    safe = {}
    for key, raw in value.items():
        key_text = str(key)
        if key_text not in allowed:
            raise ValueError("diagnostic field is not allowlisted")
        if key_text in {"count", "record_index"}:
            if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
                raise ValueError("diagnostic integer is invalid")
            safe[key_text] = str(raw)
        elif key_text == "position":
            safe[key_text] = json.dumps(_canonical_position(raw), sort_keys=True, separators=(",", ":"))
        else:
            if not isinstance(raw, str) or not raw or len(raw) > 80:
                raise ValueError("diagnostic enum is invalid")
            if not all(character.isalnum() or character in "._:-" for character in raw):
                raise ValueError("diagnostic enum is invalid")
            safe[key_text] = raw
    return safe


def _is_opaque_value(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 69
        and value.startswith("hmac:")
        and all(character in "0123456789abcdef" for character in value[5:])
    )
