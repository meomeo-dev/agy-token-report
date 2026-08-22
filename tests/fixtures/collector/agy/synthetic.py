"""Build content-free SQLite and protobuf-wire fixtures for the agy adapter."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional


SCHEMA_SQL = (
    "CREATE TABLE battle_mode_infos (idx INTEGER PRIMARY KEY, data BLOB)",
    "CREATE TABLE executor_metadata (idx INTEGER PRIMARY KEY, data BLOB)",
    "CREATE TABLE gen_metadata (idx INTEGER PRIMARY KEY, data BLOB, size INTEGER NOT NULL)",
    "CREATE TABLE parent_references (idx INTEGER PRIMARY KEY, data BLOB)",
    "CREATE TABLE steps (idx INTEGER PRIMARY KEY, step_type INTEGER NOT NULL, "
    "status INTEGER NOT NULL, has_subtrajectory NUMERIC NOT NULL, metadata BLOB, "
    "error_details BLOB, permissions BLOB, task_details BLOB, render_info BLOB, "
    "step_payload BLOB, step_format INTEGER NOT NULL)",
    "CREATE TABLE trajectory_meta (trajectory_id TEXT PRIMARY KEY, cascade_id TEXT, "
    "trajectory_type INTEGER, source INTEGER)",
    "CREATE TABLE trajectory_metadata_blob (id TEXT PRIMARY KEY, data BLOB)",
)


def create_database(
    path: Path,
    *,
    with_context: bool = True,
    rows: int = 2,
) -> Path:
    path = Path(path)
    connection = sqlite3.connect(str(path))
    try:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA user_version=1")
        for statement in SCHEMA_SQL:
            connection.execute(statement)
        connection.execute(
            "INSERT INTO trajectory_meta VALUES (?, ?, ?, ?)",
            ("fixture-trajectory", "fixture-cascade", 1, 1),
        )
        if with_context:
            connection.execute(
                "INSERT INTO trajectory_metadata_blob VALUES (?, ?)",
                ("main", context_blob()),
            )
        for idx in range(rows):
            append_step(connection, idx, input_tokens=10 + idx, output_tokens=4 + idx)
        connection.commit()
    finally:
        connection.close()
    return path


def append_step(
    connection: sqlite3.Connection,
    idx: int,
    *,
    input_tokens: int = 10,
    output_tokens: int = 4,
    cache_read_tokens: Optional[int] = 2,
    reasoning_tokens: Optional[int] = 1,
    malformed: bool = False,
) -> None:
    metadata = b"\x80" if malformed else encode_step_metadata(
        idx,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cache_read_tokens,
        reasoning_tokens=reasoning_tokens,
    )
    connection.execute(
        """INSERT INTO steps (
            idx, step_type, status, has_subtrajectory, metadata,
            error_details, permissions, task_details, render_info,
            step_payload, step_format
        ) VALUES (?, ?, ?, ?, ?, NULL, NULL, NULL, NULL, NULL, ?)""",
        (idx, 7, 1, 0, metadata, 1),
    )


def encode_step_metadata(
    idx: int,
    *,
    input_tokens: int = 10,
    output_tokens: int = 4,
    cache_read_tokens: Optional[int] = 2,
    reasoning_tokens: Optional[int] = 1,
) -> bytes:
    start = datetime(2026, 8, 20, 12, 0, idx, tzinfo=timezone.utc)
    finish = start.replace(microsecond=start.microsecond + 500_000)
    usage = b"".join(
        (
            varint_field(1, 1298),
            varint_field(2, input_tokens),
            varint_field(3, output_tokens),
            varint_field(5, cache_read_tokens or 0),
            varint_field(6, input_tokens + (cache_read_tokens or 0)),
            varint_field(9, reasoning_tokens or 0),
            varint_field(10, output_tokens),
        )
    )
    return b"".join(
        (
            bytes_field(1, timestamp_field(start)),
            bytes_field(8, timestamp_field(finish)),
            bytes_field(9, usage),
        )
    )


def context_blob() -> bytes:
    workspace = bytes_field(1, b"file:///fixture/workspace")
    role = bytes_field(2, b"fixture-agent")
    return bytes_field(1, workspace) + bytes_field(8, role)


def timestamp_field(value: datetime) -> bytes:
    seconds = int(value.timestamp())
    nanos = value.microsecond * 1000
    return varint_field(1, seconds) + varint_field(2, nanos)


def bytes_field(field_number: int, value: bytes) -> bytes:
    return varint_field(field_number, len(value), wire_type=2) + value


def varint_field(field_number: int, value: int, *, wire_type: int = 0) -> bytes:
    return encode_varint((field_number << 3) | wire_type) + encode_varint(value)


def encode_varint(value: int) -> bytes:
    if value < 0:
        raise ValueError("fixture varint must be non-negative")
    output = bytearray()
    while value >= 0x80:
        output.append((value & 0x7F) | 0x80)
        value >>= 7
    output.append(value)
    return bytes(output)
