"""Bounded read-only SQLite helpers for the OpenCode adapter."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Tuple

from .jsonl import (
    MAX_JSONL_LINE_BYTES,
    bounded_float,
    bounded_int,
    parse_unix_milliseconds,
)


def open_readonly(path: Path, timeout: float) -> sqlite3.Connection:
    try:
        connection = sqlite3.connect(
            path.resolve().as_uri() + "?mode=ro",
            uri=True,
            timeout=timeout,
        )
        connection.execute("PRAGMA query_only = ON")
        return connection
    except sqlite3.OperationalError as exc:
        if "unable to open" in str(exc).lower():
            raise PermissionError("OpenCode database is unreadable") from exc
        raise


def read_core_schema(connection: sqlite3.Connection) -> Tuple[Dict[str, str], str]:
    fields: Dict[str, str] = {}
    schema = []
    for table in ("message", "part", "session"):
        quoted = table.replace('"', '""')
        columns = [
            (str(row[1]), str(row[2]).lower(), int(row[3]), int(row[5]))
            for row in connection.execute('PRAGMA table_info("%s")' % quoted)
        ]
        schema.append((table, tuple(columns)))
        for name, declared, _not_null, _primary_key in columns:
            fields["sqlite.%s.%s" % (table, name)] = sqlite_type(declared)
    encoded = json.dumps(schema, sort_keys=True, separators=(",", ":"))
    return fields, hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def add_message_probe_fields(
    fields: Dict[str, str],
    payload: Mapping[str, Any],
) -> None:
    model = payload.get("model")
    tokens = payload.get("tokens")
    if isinstance(model, Mapping):
        if isinstance(model.get("providerID"), str):
            fields["provider_id"] = "string"
        if isinstance(model.get("modelID"), str):
            fields["model_id"] = "string"
    if isinstance(payload.get("role"), str):
        fields["message.role"] = "string"
    if isinstance(tokens, Mapping):
        for key in ("input", "output", "reasoning", "total"):
            if bounded_int(tokens.get(key)) is not None:
                fields["message.tokens.%s" % key] = "integer"
        cache = tokens.get("cache")
        if isinstance(cache, Mapping):
            for key in ("read", "write"):
                if bounded_int(cache.get(key)) is not None:
                    fields["message.tokens.cache.%s" % key] = "integer"
    if bounded_float(payload.get("cost")) is not None:
        fields["message.cost"] = "number"


def usage(tokens: Mapping[str, Any]) -> Optional[Dict[str, int]]:
    cache = tokens.get("cache")
    if not isinstance(cache, Mapping):
        cache = {}
    values = {
        "input_tokens": bounded_int(tokens.get("input")),
        "output_tokens": bounded_int(tokens.get("output")),
        "reasoning_tokens": bounded_int(tokens.get("reasoning")),
        "cache_read_tokens": bounded_int(cache.get("read")),
        "cache_write_tokens": bounded_int(cache.get("write")),
    }
    return {key: value for key, value in values.items() if value is not None} or None


def model_fields(payload: Mapping[str, Any]):
    model = payload.get("model")
    if not isinstance(model, Mapping):
        return None, None, None
    return (
        string_or_none(model.get("providerID")),
        string_or_none(model.get("modelID")),
        string_or_none(model.get("variant")),
    )


def message_time(payload: Mapping[str, Any], fallback: Any):
    timing = payload.get("time")
    if isinstance(timing, Mapping):
        for key in ("completed", "created"):
            parsed = parse_unix_milliseconds(timing.get(key))
            if parsed is not None:
                return parsed
    return parse_unix_milliseconds(fallback)


def session_fields(connection: sqlite3.Connection, session_id: str):
    row = connection.execute(
        """SELECT project_id, workspace_id, parent_id FROM session
             WHERE id = ? LIMIT 1""",
        (session_id,),
    ).fetchone()
    if row is None:
        return None, None, None
    return tuple(string_or_none(value) for value in row)


def bounded_length(value: Any) -> bool:
    return isinstance(value, int) and 0 <= value <= MAX_JSONL_LINE_BYTES


def string_or_none(value: Any) -> Optional[str]:
    return value if isinstance(value, str) and value else None


def sqlite_type(declared: str) -> str:
    if "int" in declared:
        return "integer"
    if any(item in declared for item in ("real", "numeric", "float", "double")):
        return "number"
    if any(item in declared for item in ("char", "text", "clob")):
        return "string"
    if "blob" in declared:
        return "bytes"
    return "unknown"


def sqlite_header_digest(path: Path) -> str:
    with path.open("rb") as handle:
        # Bytes after offset 23 include counters which change during appends.
        return hashlib.sha256(handle.read(24)).hexdigest()


def stat_fingerprint(path: Path) -> str:
    stat = path.stat()
    material = "%s:%s:%s:%s" % (
        stat.st_dev,
        stat.st_ino,
        stat.st_size,
        stat.st_mtime_ns,
    )
    return hashlib.sha256(material.encode("ascii")).hexdigest()
