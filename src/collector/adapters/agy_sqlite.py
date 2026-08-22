"""Read-only SQLite structure and local source helpers for Antigravity."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional, Tuple

from .agy_wire import (
    WireDecodeError,
    decode_text,
    first_bytes,
    nested_messages,
    parse_message,
)


@dataclass(frozen=True)
class SourceContext:
    conversation_id: str
    workspace_uri: Optional[str]
    role_name: Optional[str]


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
            raise PermissionError("Antigravity database is unreadable") from exc
        raise


def read_schema(connection: sqlite3.Connection) -> Tuple[Dict[str, str], str]:
    fields = {}
    schema = []
    try:
        table_rows = connection.execute("PRAGMA table_list")
        for table_row in table_rows:
            table_name = str(table_row[1])
            if table_name.startswith("sqlite_"):
                continue
            columns = _table_columns(connection, table_name)
            schema.append((table_name, tuple(columns)))
            for name, declared, _not_null, _primary_key in columns:
                fields["sqlite.%s.%s" % (table_name, name)] = sqlite_type(declared)
    except sqlite3.OperationalError as exc:
        if "unable to open" in str(exc).lower():
            raise PermissionError("Antigravity database is unreadable") from exc
        raise
    encoded = json.dumps(sorted(schema), sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    return fields, digest


def _table_columns(connection: sqlite3.Connection, table_name: str):
    quoted = table_name.replace('"', '""')
    return [
        (str(column[1]), str(column[2]).lower(), int(column[3]), int(column[5]))
        for column in connection.execute('PRAGMA table_info("%s")' % quoted)
    ]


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


def read_source_context(connection: sqlite3.Connection, path: Path) -> SourceContext:
    conversation_id = path.stem
    try:
        row = connection.execute(
            "SELECT trajectory_id FROM trajectory_meta LIMIT 1"
        ).fetchone()
        if row and isinstance(row[0], str) and row[0]:
            conversation_id = row[0]
    except sqlite3.DatabaseError:
        pass
    workspace_uri = role_name = None
    try:
        row = connection.execute(
            "SELECT data FROM trajectory_metadata_blob WHERE id='main'"
        ).fetchone()
        if row and row[0]:
            workspace_uri, role_name = parse_context_blob(row[0])
    except (sqlite3.DatabaseError, WireDecodeError):
        pass
    return SourceContext(conversation_id, workspace_uri, role_name)


def parse_context_blob(blob: bytes) -> Tuple[Optional[str], Optional[str]]:
    message = parse_message(blob)
    workspace = role = None
    for nested in nested_messages(message, 1):
        candidate = decode_text(first_bytes(nested, 1))
        if candidate:
            workspace = candidate
            break
    for nested in nested_messages(message, 8):
        candidate = decode_text(first_bytes(nested, 2))
        if candidate:
            role = candidate
            break
    return workspace, role


def stat_fingerprint(path: Path) -> str:
    stat = path.stat()
    material = "%s:%s:%s:%s" % (
        stat.st_dev,
        stat.st_ino,
        stat.st_size,
        stat.st_mtime_ns,
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def header_fingerprint(path: Path) -> str:
    """Hash only the SQLite file header, never a page containing user data."""

    with path.open("rb") as handle:
        header = handle.read(100)
    return hashlib.sha256(header).hexdigest()
