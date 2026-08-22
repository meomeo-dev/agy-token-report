"""Read-only OpenCode SQLite message usage adapter."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Tuple

from src.model_registry import ModelRegistry, ModelSelector, SourceFingerprint
from src.model_registry import build_fingerprint
from src.models import CostObservation, RawAttributeEvent, SourceCursor
from src.models import SourceReference, TokenUsage

from ..contracts import SourceBatch
from ..account_identity import AccountResolution, CallableAccountResolver
from ..diagnostics import ParseDiagnostic, utc_now
from .jsonl import (
    bounded_float,
    bounded_int,
    bounded_json,
    opaque_key,
    revision_digest,
)
from .opencode_sqlite import (
    add_message_probe_fields,
    bounded_length,
    message_time,
    model_fields,
    open_readonly,
    read_core_schema,
    session_fields,
    sqlite_header_digest,
    stat_fingerprint,
    string_or_none,
    usage,
)


PARSER_VERSION = "opencode-sqlite-message-v1"
SOURCE_SCHEMA_VERSION = "opencode-sqlite-core-v1"


@dataclass(frozen=True)
class OpenCodeAdapterConfig:
    database_root: Path
    device_key: str
    install_secret: bytes
    tool_installation_key: Optional[str] = None
    max_messages: int = 1000
    probe_rows: int = 32
    sqlite_timeout: float = 0.5
    account_resolver: Any = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "database_root", Path(self.database_root))
        object.__setattr__(self, "install_secret", bytes(self.install_secret))
        if not self.device_key or not self.install_secret:
            raise ValueError("device_key and install_secret must not be empty")
        if self.tool_installation_key and not self.tool_installation_key.startswith("hmac:"):
            raise ValueError("tool_installation_key must be opaque")
        if self.max_messages < 1 or self.probe_rows < 1:
            raise ValueError("adapter row bounds must be positive")
        if self.sqlite_timeout <= 0:
            raise ValueError("sqlite_timeout must be positive")


class OpenCodeAdapter:
    name = "opencode"

    def __init__(
        self,
        config: OpenCodeAdapterConfig,
        *,
        registry: Optional[ModelRegistry] = None,
    ) -> None:
        self.config = config
        self.selector = ModelSelector(registry or ModelRegistry.load())
        self.tool_installation_key = config.tool_installation_key or opaque_key(
            config.install_secret,
            "opencode-installation",
            str(config.database_root.expanduser().resolve()),
        )
        self._fingerprints: Dict[str, SourceFingerprint] = {}

    def discover_sources(self) -> Tuple[SourceReference, ...]:
        root = self.config.database_root.expanduser()
        if root.is_symlink():
            raise PermissionError("OpenCode database root symlink is not allowed")
        if not root.exists():
            raise FileNotFoundError("OpenCode database root is not installed")
        if root.is_file():
            paths = (root.resolve(),) if root.suffix == ".db" else ()
        elif root.is_dir():
            try:
                paths = tuple(
                    sorted(
                        path.resolve()
                        for path in root.glob("*.db")
                        if path.is_file() and not path.is_symlink()
                    )
                )
            except OSError as exc:
                raise PermissionError("OpenCode database root is unreadable") from exc
        else:
            raise PermissionError("OpenCode database root is unreadable")
        return tuple(self._source_reference(path) for path in paths)

    def fingerprint_source(self, source: SourceReference) -> SourceFingerprint:
        path = self._path_for_source(source)
        with open_readonly(path, self.config.sqlite_timeout) as connection:
            fields, schema_digest = read_core_schema(connection)
            probe_fields, part_types = self._probe_payload(connection)
        fields.update(probe_fields)
        fingerprint = build_fingerprint(
            self.name,
            "sqlite",
            fields,
            format_kind="relational_json",
            event_kinds=("message_usage",) if "message.tokens.input" in fields else (),
            observed_values={"part_types": part_types} if part_types else None,
            database_schema_digest=schema_digest,
            timestamp_unit="unix_milliseconds",
            capabilities=("json_column", "message_rowid", "parts", "usage", "cost"),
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
    ):
        return self.selector.select(fingerprint, allow_fallback=allow_fallback)

    def read_incremental(
        self,
        source: SourceReference,
        cursor: Optional[SourceCursor],
        selection,
    ) -> SourceBatch:
        fingerprint = self._fingerprints.get(source.source_key)
        if fingerprint is None:
            fingerprint = self.fingerprint_source(source)
        last_rowid = _cursor_rowid(cursor, source)
        path = self._path_for_source(source)
        with open_readonly(path, self.config.sqlite_timeout) as connection:
            rows = connection.execute(
                """SELECT rowid, id, session_id, time_created, time_updated,
                          data, length(data)
                     FROM message WHERE rowid > ? ORDER BY rowid LIMIT ?""",
                (last_rowid, self.config.max_messages),
            ).fetchall()
            events, diagnostics, event_positions = self._events_for_rows(
                connection, source, selection, rows
            )
            upper_bound = int(
                connection.execute(
                    "SELECT COALESCE(MAX(rowid), ?) FROM message", (last_rowid,)
                ).fetchone()[0]
            )
        next_rowid = int(rows[-1][0]) if rows else last_rowid
        return SourceBatch(
            provider=self.name,
            source=source,
            fingerprint=fingerprint,
            selection=selection,
            events=events,
            next_position={"last_message_rowid": next_rowid},
            position_upper_bound={"last_message_rowid": upper_bound},
            event_positions=event_positions,
            diagnostics=diagnostics,
        )

    def _probe_payload(
        self,
        connection: sqlite3.Connection,
    ) -> Tuple[Dict[str, str], Tuple[str, ...]]:
        fields: Dict[str, str] = {}
        part_types = set()
        message_rows = connection.execute(
            """SELECT data, length(data) FROM message
                 ORDER BY rowid DESC LIMIT ?""",
            (self.config.probe_rows,),
        ).fetchall()
        for data, length in message_rows:
            if not bounded_length(length):
                continue
            payload = bounded_json(data)
            if payload is not None:
                add_message_probe_fields(fields, payload)
        part_rows = connection.execute(
            """SELECT data, length(data) FROM part
                 ORDER BY rowid DESC LIMIT ?""",
            (self.config.probe_rows,),
        ).fetchall()
        for data, length in part_rows:
            if not bounded_length(length):
                continue
            payload = bounded_json(data)
            if payload is None:
                continue
            part_type = payload.get("type")
            if isinstance(part_type, str) and len(part_type) <= 64:
                part_types.add(part_type)
        if part_types:
            fields["part_types"] = "sequence"
        return fields, tuple(sorted(part_types))

    def _events_for_rows(
        self,
        connection: sqlite3.Connection,
        source: SourceReference,
        selection,
        rows,
    ):
        events = []
        event_positions = []
        diagnostics = []
        observed_at = utc_now()
        for index, row in enumerate(rows):
            rowid, message_id, session_id, created, updated, data, length = row
            if not bounded_length(length):
                diagnostics.append(_partial(source, index, "message_data_rejected"))
                continue
            payload = bounded_json(data)
            if payload is None:
                diagnostics.append(_partial(source, index, "message_data_rejected"))
                continue
            event = self._event_for_message(
                connection,
                source,
                selection,
                int(rowid),
                message_id,
                session_id,
                created,
                updated,
                payload,
                observed_at,
            )
            if event is not None:
                events.append(event)
                event_positions.append({"last_message_rowid": int(rowid)})
        return tuple(events), tuple(diagnostics), tuple(event_positions)

    def _event_for_message(
        self,
        connection: sqlite3.Connection,
        source: SourceReference,
        selection,
        rowid: int,
        message_id: Any,
        session_id: Any,
        created: Any,
        updated: Any,
        payload: Mapping[str, Any],
        observed_at,
    ) -> Optional[RawAttributeEvent]:
        token_data = payload.get("tokens")
        if not isinstance(token_data, Mapping):
            return None
        usage_values = usage(token_data)
        cost_amount = bounded_float(payload.get("cost"))
        if usage_values is None and cost_amount is None:
            return None
        event_time = message_time(payload, created)
        if event_time is None:
            return None
        message_id = string_or_none(message_id)
        session_id = string_or_none(session_id)
        if message_id is None or session_id is None:
            return None
        provider_id, model_id, variant = model_fields(payload)
        parts = self._part_types(connection, message_id)
        project_id, workspace_id, parent_session_id = session_fields(
            connection, session_id
        )
        account_resolution = self._account_resolution(payload)
        account_id = account_resolution.identity
        source_path = self._path_for_source(source)
        attributes: Dict[str, Any] = {
            "database_id": str(source_path),
            "account_id": account_id,
            "installation_id": str(self.config.database_root.expanduser().resolve()),
            "session_id": session_id,
            "message_id": message_id,
            "parent_id": string_or_none(payload.get("parentID")) or parent_session_id,
            "workspace_uri": workspace_id or project_id,
            "provider_id": provider_id,
            "model_id": model_id,
            "part_types": parts,
            "role": string_or_none(payload.get("role")),
            "variant": variant,
            "finish": string_or_none(payload.get("finish")),
            "is_subtask": parent_session_id is not None,
            "reported_cost": cost_amount,
            "tool_names": (),
        }
        attributes = {key: value for key, value in attributes.items() if value is not None}
        identity = (source.source_generation or "unknown") + ":" + message_id
        event_id = opaque_key(self.config.install_secret, "opencode-event", identity)
        revision = revision_digest(
            {
                "rowid": rowid,
                "message": opaque_key(
                    self.config.install_secret, "opencode-message", message_id
                ),
                "updated": bounded_int(updated),
                "provider": provider_id,
                "model": model_id,
                "usage": usage_values or {},
                "cost": cost_amount,
                "parts": parts,
            }
        )
        return RawAttributeEvent(
            event_id=event_id,
            event_version=1,
            revision_hash=revision,
            event_type="model_usage",
            event_time=event_time,
            observed_at=observed_at,
            device_id=self.config.device_key,
            provider=self.name,
            client="opencode",
            source=source,
            observation_mode="delta",
            parser_version=PARSER_VERSION,
            model_versions=selection.model_versions,
            model_selection_status=selection.status,
            account_namespace=(
                account_resolution.namespace
                or (provider_id if account_id else None)
            ),
            account_status=account_resolution.status,
            tool_installation_key=self.tool_installation_key,
            model_name=model_id,
            usage=TokenUsage(**(usage_values or {})),
            cost=CostObservation(
                amount=cost_amount,
                basis="provider_reported" if cost_amount is not None else "unknown",
            ),
            attributes=attributes,
        )

    def _part_types(
        self,
        connection: sqlite3.Connection,
        message_id: str,
    ) -> Tuple[str, ...]:
        rows = connection.execute(
            """SELECT data, length(data) FROM part
                 WHERE message_id = ? ORDER BY time_created, id""",
            (message_id,),
        ).fetchall()
        part_types = []
        for data, length in rows:
            if not bounded_length(length):
                continue
            payload = bounded_json(data)
            part_type = payload.get("type") if payload is not None else None
            if isinstance(part_type, str) and len(part_type) <= 64:
                part_types.append(part_type)
        return tuple(part_types)

    def _source_reference(self, path: Path) -> SourceReference:
        stat = path.stat()
        generation_material = "%s:%s:%s:%s" % (
            stat.st_dev,
            stat.st_ino,
            getattr(stat, "st_birthtime_ns", 0),
            sqlite_header_digest(path),
        )
        return SourceReference(
            source_kind="sqlite",
            source_key=opaque_key(
                self.config.install_secret, "opencode-source", str(path)
            ),
            source_schema_version=SOURCE_SCHEMA_VERSION,
            source_generation=opaque_key(
                self.config.install_secret,
                "opencode-generation",
                generation_material,
            ),
            local_locator=str(path),
            fingerprint=stat_fingerprint(path),
        )

    def _path_for_source(self, source: SourceReference) -> Path:
        if source.local_locator is None:
            raise ValueError("source has no local locator")
        raw_path = Path(source.local_locator).expanduser()
        if raw_path.is_symlink():
            raise PermissionError("OpenCode database symlink is not allowed")
        path = raw_path.resolve()
        root = self.config.database_root.expanduser().resolve()
        if path != root and root not in path.parents:
            raise PermissionError("OpenCode database escapes configured root")
        expected = opaque_key(
            self.config.install_secret, "opencode-source", str(path)
        )
        if source.source_kind != "sqlite" or expected != source.source_key:
            raise ValueError("source locator does not match source key")
        return path

    def _account_resolution(self, payload: Mapping[str, Any]) -> AccountResolution:
        resolver = self.config.account_resolver
        if resolver is None:
            return AccountResolution.unconfigured()
        if hasattr(resolver, "resolve"):
            result = resolver.resolve(payload)
        elif callable(resolver):
            result = CallableAccountResolver(resolver, None).resolve(payload)
        else:
            raise TypeError("account resolver must be callable or resolve-capable")
        if not isinstance(result, AccountResolution):
            raise TypeError("account resolver returned an invalid result")
        return result


def _cursor_rowid(cursor: Optional[SourceCursor], source: SourceReference) -> int:
    if cursor is None:
        return 0
    if cursor.provider != "opencode" or cursor.source_key != source.source_key:
        raise ValueError("cursor does not belong to source")
    if cursor.source_generation != source.source_generation:
        raise ValueError("cursor source generation mismatch")
    value = cursor.position.get("last_message_rowid", 0)
    if not isinstance(value, int) or value < 0:
        raise ValueError("cursor message rowid is invalid")
    return value


def _partial(
    source: SourceReference,
    index: int,
    detail: str,
) -> ParseDiagnostic:
    return ParseDiagnostic(
        provider="opencode",
        source_key=source.source_key,
        code="partial_parse",
        detail=detail,
        record_index=index,
    )
