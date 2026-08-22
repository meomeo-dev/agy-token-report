"""Read-only Antigravity SQLite adapter with bounded wire decoding."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, Mapping, Optional, Tuple

from src.model_registry import (
    ModelRegistry,
    ModelSelection,
    ModelSelector,
    SourceFingerprint,
    build_fingerprint,
)
from src.models import (
    ActivityMetrics,
    RawAttributeEvent,
    SourceCursor,
    SourceReference,
)
from src.models.source import AgySourceRecord

from ..contracts import SourceBatch
from ..diagnostics import ParseDiagnostic, utc_now
from .agy_account import AccountResolution, AgyAccountTimeline
from .agy_projection import (
    build_source_record,
    duration_ms,
    event_attributes,
    opaque_key,
    revision_hash,
)
from .agy_sqlite import (
    SourceContext,
    open_readonly,
    read_schema,
    read_source_context,
    header_fingerprint,
    stat_fingerprint,
)
from .agy_wire import (
    MAX_BLOB_BYTES,
    WireDecodeError,
    first_varint,
    nested_messages,
    parse_message,
    parse_timestamp,
)


PARSER_VERSION = "agy-protobuf-wire-v1"
SOURCE_SCHEMA_VERSION = "agy-sqlite-envelope-v1"


@dataclass(frozen=True)
class AgyAdapterConfig:
    """Local paths and identities needed by one Antigravity installation."""

    database_root: Path
    device_key: str
    install_secret: bytes
    tool_installation_key: Optional[str] = None
    gemini_root: Optional[Path] = None
    max_steps: int = 1000
    probe_rows: int = 32
    sqlite_timeout: float = 0.5

    def __post_init__(self) -> None:
        object.__setattr__(self, "database_root", Path(self.database_root))
        object.__setattr__(self, "install_secret", bytes(self.install_secret))
        if self.gemini_root is not None:
            object.__setattr__(self, "gemini_root", Path(self.gemini_root))
        if not self.device_key or not self.install_secret:
            raise ValueError("device_key and install_secret must not be empty")
        if self.tool_installation_key:
            if not self.tool_installation_key.startswith("hmac:"):
                raise ValueError("tool_installation_key must be opaque")
        if self.max_steps < 1 or self.probe_rows < 1:
            raise ValueError("adapter row bounds must be positive")
        if self.sqlite_timeout <= 0:
            raise ValueError("sqlite_timeout must be positive")


class AgyAdapter:
    """ProviderAdapter for one directory of Antigravity conversation databases."""

    name = "agy"

    def __init__(
        self,
        config: AgyAdapterConfig,
        *,
        registry: Optional[ModelRegistry] = None,
        account_resolver: Optional[
            Callable[[Optional[datetime]], AccountResolution]
        ] = None,
    ) -> None:
        self.config = config
        self.selector = ModelSelector(registry or ModelRegistry.load())
        timeline = AgyAccountTimeline.from_root(self._gemini_root())
        self.account_resolver = account_resolver or timeline.resolve
        self.tool_installation_key = config.tool_installation_key or opaque_key(
            config.install_secret,
            "agy-installation",
            str(config.database_root.expanduser().resolve()),
        )
        self._fingerprints: Dict[str, SourceFingerprint] = {}

    def discover_sources(self) -> Tuple[SourceReference, ...]:
        root = self.config.database_root.expanduser()
        if root.is_symlink():
            raise PermissionError("Antigravity database root symlink is not allowed")
        if not root.exists():
            raise FileNotFoundError("Antigravity database root is not installed")
        if not root.is_dir():
            raise PermissionError("Antigravity database root is not a directory")
        try:
            paths = sorted(
                path for path in root.glob("*.db")
                if path.is_file() and not path.is_symlink()
            )
        except OSError as exc:
            raise PermissionError("Antigravity database root is unreadable") from exc
        return tuple(self._source_reference(path) for path in paths)

    def fingerprint_source(self, source: SourceReference) -> SourceFingerprint:
        path = self._path_for_source(source)
        with open_readonly(path, self.config.sqlite_timeout) as connection:
            fields, schema_digest = read_schema(connection)
            probe_fields, capabilities, timestamp_unit = self._probe_payload(connection)
        fields.update(probe_fields)
        fingerprint = build_fingerprint(
            self.name,
            "sqlite",
            fields,
            format_kind="relational_append",
            event_kinds=("model_usage",) if "usage" in capabilities else (),
            database_schema_digest=schema_digest,
            timestamp_unit=timestamp_unit,
            capabilities=tuple(capabilities),
            source_generation=source.source_generation,
            schema_digest=schema_digest,
        )
        self._fingerprints[source.source_key] = fingerprint
        return fingerprint

    def select_model(
        self,
        fingerprint: SourceFingerprint,
        *,
        allow_fallback: bool = False,
    ) -> ModelSelection:
        return self.selector.select(fingerprint, allow_fallback=allow_fallback)

    def read_incremental(
        self,
        source: SourceReference,
        cursor: Optional[SourceCursor],
        selection: ModelSelection,
    ) -> SourceBatch:
        fingerprint = self._fingerprints.get(source.source_key)
        if fingerprint is None:
            fingerprint = self.fingerprint_source(source)
        last_step = _cursor_position(cursor, source)
        path = self._path_for_source(source)
        observed_at = utc_now()
        diagnostics = []
        events = []
        event_positions = []
        with open_readonly(path, self.config.sqlite_timeout) as connection:
            context = read_source_context(connection, path)
            rows = connection.execute(
                """SELECT idx, step_type, status, metadata, length(metadata)
                    FROM steps WHERE idx > ? ORDER BY idx LIMIT ?""",
                (last_step, self.config.max_steps),
            ).fetchall()
            upper_bound = int(
                connection.execute(
                    "SELECT COALESCE(MAX(idx), ?) FROM steps", (last_step,)
                ).fetchone()[0]
            )
        for record_index, row in enumerate(rows):
            try:
                records = self._parse_step(source, context, row, observed_at)
                converted = tuple(self._to_event(record, selection) for record in records)
                events.extend(converted)
                event_positions.extend(
                    {"last_step_idx": int(row[0])} for _event in converted
                )
            except (WireDecodeError, ValueError, TypeError):
                diagnostics.append(
                    ParseDiagnostic(
                        provider=self.name,
                        source_key=source.source_key,
                        code="partial_parse",
                        detail="wire_record_rejected",
                        record_index=record_index,
                    )
                )
        if not rows and cursor is None:
            diagnostics.append(
                ParseDiagnostic(
                    provider=self.name,
                    source_key=source.source_key,
                    code="empty_source",
                    severity="info",
                )
            )
        next_step = int(rows[-1][0]) if rows else last_step
        return SourceBatch(
            provider=self.name,
            source=source,
            fingerprint=fingerprint,
            selection=selection,
            events=tuple(events),
            next_position={"last_step_idx": next_step},
            position_upper_bound={"last_step_idx": upper_bound},
            event_positions=tuple(event_positions),
            diagnostics=tuple(diagnostics),
        )

    def _source_reference(self, path: Path) -> SourceReference:
        if path.is_symlink():
            raise PermissionError("Antigravity database symlink is not allowed")
        resolved = path.expanduser().resolve()
        stat = resolved.stat()
        source_key = opaque_key(self.config.install_secret, "agy-source", str(resolved))
        generation_material = "%s:%s:%s" % (
            stat.st_dev,
            stat.st_ino,
            getattr(stat, "st_birthtime_ns", 0),
        )
        generation_material += ":" + header_fingerprint(resolved)
        generation = opaque_key(
            self.config.install_secret,
            "agy-generation",
            generation_material,
        )
        related = tuple(
            stat_fingerprint(companion)
            for companion in (Path(str(resolved) + "-wal"), Path(str(resolved) + "-shm"))
            if companion.exists()
        )
        return SourceReference(
            source_kind="sqlite",
            source_key=source_key,
            source_schema_version=SOURCE_SCHEMA_VERSION,
            source_generation=generation,
            local_locator=str(resolved),
            fingerprint=stat_fingerprint(resolved),
            related_fingerprints=related,
        )

    def _path_for_source(self, source: SourceReference) -> Path:
        if source.local_locator is None:
            raise ValueError("source has no local locator")
        raw_path = Path(source.local_locator).expanduser()
        if raw_path.is_symlink():
            raise PermissionError("Antigravity database symlink is not allowed")
        path = raw_path.resolve()
        root = self.config.database_root.expanduser().resolve()
        if root not in path.parents:
            raise PermissionError("Antigravity database escapes configured root")
        expected = opaque_key(self.config.install_secret, "agy-source", str(path))
        if expected != source.source_key:
            raise ValueError("source locator does not match source key")
        return path

    def _probe_payload(
        self,
        connection: sqlite3.Connection,
    ) -> Tuple[Dict[str, str], Tuple[str, ...], str]:
        fields = {}
        capabilities = {"rowid_cursor"}
        timestamp_unit = "unknown"
        try:
            rows = connection.execute(
                """SELECT metadata FROM steps WHERE metadata IS NOT NULL
                    ORDER BY idx DESC LIMIT ?""",
                (self.config.probe_rows,),
            ).fetchall()
        except sqlite3.DatabaseError:
            return fields, tuple(sorted(capabilities)), timestamp_unit
        for (metadata,) in rows:
            try:
                top = parse_message(metadata)
                if parse_timestamp(top, 1) is not None:
                    fields["payload.step.started_at"] = "timestamp"
                    timestamp_unit = "unix_seconds_nanos"
                usage_messages = nested_messages(top, 9)
                if usage_messages:
                    capabilities.update(("protobuf_wire", "usage"))
                    _add_usage_probe_fields(fields, usage_messages[0])
            except WireDecodeError:
                continue
        return fields, tuple(sorted(capabilities)), timestamp_unit

    def _parse_step(
        self,
        source: SourceReference,
        context: SourceContext,
        row: sqlite3.Row,
        observed_at: datetime,
    ) -> Tuple[AgySourceRecord, ...]:
        idx, step_type, status, metadata, metadata_length = row
        if metadata is None:
            return ()
        if metadata_length is None or metadata_length > MAX_BLOB_BYTES:
            raise WireDecodeError("step metadata exceeds parse bound")
        top = parse_message(metadata)
        started_at = parse_timestamp(top, 1)
        if started_at is None:
            if nested_messages(top, 9):
                raise WireDecodeError("usage record has no event time")
            return ()
        finished_at = parse_timestamp(top, 8)
        account = self.account_resolver(started_at)
        records = []
        for ordinal, usage_message in enumerate(nested_messages(top, 9)):
            record = build_source_record(
                source=source,
                conversation_id=context.conversation_id,
                workspace_uri=context.workspace_uri,
                role_name=context.role_name,
                account=account,
                installation_id=str(self.config.database_root.expanduser().resolve()),
                idx=int(idx),
                ordinal=ordinal,
                step_type=int(step_type),
                status=int(status),
                usage_message=usage_message,
                started_at=started_at,
                finished_at=finished_at,
                observed_at=observed_at,
            )
            if record is not None:
                records.append(record)
        return tuple(records)

    def _to_event(
        self,
        record: AgySourceRecord,
        selection: ModelSelection,
    ) -> RawAttributeEvent:
        identity = "%s:%s:%s" % (
            record.source.source_generation,
            record.step_index,
            record.source_record_id.rsplit(":", 1)[-1],
        )
        event_id = opaque_key(self.config.install_secret, "agy-event", identity)
        turn_key = opaque_key(self.config.install_secret, "agy-turn", identity)
        attributes = event_attributes(record)
        event_revision = revision_hash(record, selection, self.config.install_secret)
        event_duration_ms = duration_ms(
            record.request_started_at,
            record.request_finished_at,
        )
        return RawAttributeEvent(
            event_id=event_id,
            event_version=1,
            revision_hash=event_revision,
            event_type="model_usage",
            event_time=record.event_time,
            observed_at=record.observed_at or record.event_time,
            device_id=self.config.device_key,
            provider=self.name,
            client="antigravity-cli",
            source=record.source,
            observation_mode="delta",
            parser_version=PARSER_VERSION,
            model_versions=selection.model_versions,
            model_selection_status=selection.status,
            account_namespace="google" if record.account_id else None,
            account_status="unknown",
            tool_installation_key=self.tool_installation_key,
            turn_key=turn_key,
            model_name=("agy-model:%s" % record.model_id)
            if record.model_id is not None
            else None,
            usage=record.usage,
            activity=ActivityMetrics(duration_ms=event_duration_ms),
            attributes=attributes,
        )

    def _gemini_root(self) -> Path:
        if self.config.gemini_root is not None:
            return self.config.gemini_root.expanduser()
        root = self.config.database_root.expanduser().resolve()
        return root.parents[1] if len(root.parents) > 1 else root.parent


def _add_usage_probe_fields(fields: Dict[str, str], message: Mapping) -> None:
    names = {
        1: "model_id",
        2: "uncached_input_tokens",
        3: "output_tokens",
        5: "cache_read_tokens",
        6: "provider_field_6",
        9: "reasoning_tokens",
        10: "response_tokens",
    }
    for field_number, name in names.items():
        if first_varint(message, field_number) is not None:
            fields["payload.usage.%s" % name] = "integer"


def _cursor_position(cursor: Optional[SourceCursor], source: SourceReference) -> int:
    if cursor is None:
        return -1
    if cursor.provider != "agy" or cursor.source_key != source.source_key:
        raise ValueError("cursor does not belong to source")
    if cursor.source_generation != source.source_generation:
        raise ValueError("cursor source generation mismatch")
    value = cursor.position.get("last_step_idx", -1)
    if not isinstance(value, int) or value < -1:
        raise ValueError("cursor last_step_idx is invalid")
    return value
