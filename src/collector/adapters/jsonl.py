"""Bounded, content-free helpers shared by append-only JSONL adapters."""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Mapping, Optional, Sequence, Tuple

from src.models import SourceCursor, SourceReference


MAX_JSONL_LINE_BYTES = 2 * 1024 * 1024
DEFAULT_PROBE_LINES = 48
DEFAULT_MAX_RECORDS = 1000


@dataclass(frozen=True)
class JsonlReadResult:
    """Records read from one bounded byte range.

    ``next_offset`` never advances past an incomplete final line.  A malformed
    complete line is consumed so a bad record cannot make every future run fail.
    """

    records: Tuple[Tuple[int, int, Mapping[str, Any]], ...]
    next_offset: int
    upper_bound: int
    malformed_count: int = 0
    incomplete: bool = False
    truncated: bool = False


def opaque_key(secret: bytes, namespace: str, value: Any) -> str:
    """Return an opaque HMAC key without retaining the source value."""

    if not isinstance(value, str):
        value = str(value)
    message = (namespace + "\x1f" + value).encode("utf-8", "replace")
    return "hmac:" + hmac.new(secret, message, hashlib.sha256).hexdigest()


def revision_digest(payload: Mapping[str, Any]) -> str:
    """Hash only normalized scalar attributes used to revise an event."""

    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def bounded_json(value: Any, *, max_bytes: int = MAX_JSONL_LINE_BYTES) -> Optional[Mapping[str, Any]]:
    """Decode one bounded JSON object; never return arrays or scalar values."""

    if isinstance(value, bytes):
        if len(value) > max_bytes:
            return None
        try:
            value = value.decode("utf-8")
        except UnicodeDecodeError:
            return None
    if not isinstance(value, str) or len(value.encode("utf-8")) > max_bytes:
        return None
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    return parsed if isinstance(parsed, Mapping) else None


def read_jsonl(
    path: Path,
    *,
    offset: int = 0,
    max_records: int = DEFAULT_MAX_RECORDS,
    max_line_bytes: int = MAX_JSONL_LINE_BYTES,
) -> JsonlReadResult:
    """Read a bounded JSONL slice without loading the source into memory."""

    if offset < 0 or max_records < 1 or max_line_bytes < 1:
        raise ValueError("invalid JSONL read bounds")
    size = path.stat().st_size
    if offset > size:
        offset = 0
    records = []
    malformed = 0
    incomplete = False
    truncated = False
    next_offset = offset
    with path.open("rb") as handle:
        handle.seek(offset)
        while len(records) < max_records:
            start = handle.tell()
            raw = handle.readline(max_line_bytes + 1)
            if not raw:
                next_offset = handle.tell()
                break
            if len(raw) > max_line_bytes:
                # Consume the remainder of the line.  If the writer has not
                # emitted a newline yet, retain the start offset for retry.
                complete = raw.endswith(b"\n")
                while not complete:
                    remainder = handle.readline(max_line_bytes + 1)
                    if not remainder:
                        break
                    complete = remainder.endswith(b"\n")
                if not complete:
                    incomplete = True
                    next_offset = start
                    break
                malformed += 1
                next_offset = handle.tell()
                continue
            if not raw.endswith(b"\n") and handle.tell() >= path.stat().st_size:
                # A complete JSON object at EOF is valid; an incomplete one is
                # left for the next run.  Parsing decides which case applies.
                parsed = bounded_json(raw, max_bytes=max_line_bytes)
                if parsed is None:
                    incomplete = True
                    next_offset = start
                    break
            end = handle.tell()
            parsed = bounded_json(raw, max_bytes=max_line_bytes)
            if parsed is None:
                malformed += 1
                next_offset = end
                continue
            records.append((start, end, parsed))
            next_offset = end
        else:
            truncated = handle.tell() < size
    return JsonlReadResult(
        records=tuple(records),
        next_offset=next_offset,
        upper_bound=size,
        malformed_count=malformed,
        incomplete=incomplete,
        truncated=truncated,
    )


def discover_jsonl(
    roots: Iterable[Path],
    *,
    patterns: Sequence[str] = ("**/*.jsonl",),
) -> Tuple[Path, ...]:
    """Discover regular JSONL files with deterministic, bounded path handling."""

    found = {}
    for root in roots:
        root = Path(root).expanduser()
        if root.is_symlink():
            continue
        if not root.exists():
            continue
        if root.is_file() and root.suffix == ".jsonl":
            resolved = root.resolve()
            found[str(resolved)] = resolved
            continue
        if not root.is_dir():
            continue
        root_resolved = root.resolve()
        for pattern in patterns:
            for candidate in root.glob(pattern):
                try:
                    if candidate.is_symlink():
                        continue
                    if candidate.is_file() and candidate.suffix == ".jsonl":
                        resolved = candidate.resolve()
                        if root_resolved not in resolved.parents:
                            continue
                        found[str(resolved)] = resolved
                except OSError:
                    continue
    return tuple(found[key] for key in sorted(found))


def source_reference(
    path: Path,
    *,
    secret: bytes,
    source_schema_version: str,
    namespace: str,
) -> SourceReference:
    """Build a path-free source identity; generation survives append writes."""

    path = Path(path).expanduser()
    if path.is_symlink():
        raise PermissionError("JSONL symlink source is not allowed")
    resolved = path.resolve()
    stat = resolved.stat()
    generation_material = ":".join(
        (
            str(stat.st_dev),
            str(stat.st_ino),
            str(getattr(stat, "st_birthtime_ns", 0)),
            _header_digest(resolved),
        )
    )
    return SourceReference(
        source_kind="jsonl",
        source_key=opaque_key(secret, namespace + "-source", str(resolved)),
        source_schema_version=source_schema_version,
        source_generation=opaque_key(secret, namespace + "-generation", generation_material),
        local_locator=str(resolved),
        fingerprint=_stat_fingerprint(resolved),
    )


def validate_cursor(
    cursor: Optional[SourceCursor],
    source: SourceReference,
    provider: str,
) -> int:
    """Return a safe byte offset for a source cursor."""

    if cursor is None:
        return 0
    if cursor.provider != provider or cursor.source_key != source.source_key:
        raise ValueError("cursor does not belong to source")
    if cursor.source_generation != source.source_generation:
        raise ValueError("cursor source generation mismatch")
    offset = cursor.position.get("byte_offset", 0)
    if not isinstance(offset, int) or offset < 0:
        raise ValueError("cursor byte offset is invalid")
    return offset


def get_path(value: Mapping[str, Any], path: Sequence[str]) -> Any:
    """Read a fixed nested path; dynamic keys are never traversed."""

    current: Any = value
    for key in path:
        if not isinstance(current, Mapping):
            return None
        current = current.get(key)
    return current


def primitive_type(value: Any) -> Optional[str]:
    """Map a value to the structural types understood by the registry."""

    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int) and not isinstance(value, bool):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, Mapping):
        return "mapping"
    if isinstance(value, (tuple, list)):
        return "sequence"
    return None


def merge_field_types(
    records: Iterable[Mapping[str, Any]],
    paths: Mapping[str, Sequence[str]],
) -> Dict[str, str]:
    """Collect only fixed-path primitive type evidence from bounded records."""

    fields: Dict[str, str] = {}
    for record in records:
        for output_path, input_path in paths.items():
            value = get_path(record, input_path)
            type_name = primitive_type(value)
            if type_name is not None:
                fields.setdefault(output_path, type_name)
    return fields


def parse_datetime(value: Any) -> Optional[datetime]:
    """Parse an ISO timestamp without accepting arbitrary source text."""

    if not isinstance(value, str) or len(value) > 80:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def parse_unix_milliseconds(value: Any) -> Optional[datetime]:
    """Convert a bounded Unix-millisecond number to UTC."""

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value < 0 or value > 4102444800000:  # 2100-01-01, bounded sanity check
        return None
    return datetime.fromtimestamp(float(value) / 1000.0, tz=timezone.utc)


def bounded_int(value: Any) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def bounded_float(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value < 0:
        return None
    return float(value)


def _stat_fingerprint(path: Path) -> str:
    stat = path.stat()
    material = "%s:%s:%s:%s" % (
        stat.st_dev,
        stat.st_ino,
        stat.st_size,
        stat.st_mtime_ns,
    )
    return hashlib.sha256(material.encode("ascii")).hexdigest()


def _header_digest(path: Path) -> str:
    with path.open("rb") as handle:
        # The first complete record is stable under append even when the file
        # was initially shorter than a fixed-size header window.
        return hashlib.sha256(handle.readline(MAX_JSONL_LINE_BYTES + 1)).hexdigest()
