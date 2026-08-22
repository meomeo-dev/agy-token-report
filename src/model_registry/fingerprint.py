"""Content-free source structure fingerprints used for model discovery."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Mapping, Optional, Sequence, Tuple


FieldSignature = Tuple[Tuple[str, str], ...]
ObservedValues = Tuple[Tuple[str, Tuple[str, ...]], ...]


def _non_empty(name: str, value: str) -> None:
    if not value:
        raise ValueError("%s must not be empty" % name)


@dataclass(frozen=True)
class SourceFingerprint:
    """Normalized structural evidence; values never contain source content."""

    tool_family: str
    source_kind: str
    format_kind: str = "unknown"
    field_signature: FieldSignature = ()
    event_kind_set: Tuple[str, ...] = ()
    observed_values: ObservedValues = ()
    database_schema_digest: Optional[str] = None
    timestamp_unit: str = "unknown"
    capability_flags: Tuple[str, ...] = ()
    source_generation: Optional[str] = None
    schema_digest: str = ""

    def __post_init__(self) -> None:
        _non_empty("tool_family", self.tool_family)
        _non_empty("source_kind", self.source_kind)
        _non_empty("format_kind", self.format_kind)
        _non_empty("timestamp_unit", self.timestamp_unit)

    @property
    def digest(self) -> str:
        """Return a stable digest of structure, excluding source generation."""

        if self.schema_digest:
            return self.schema_digest
        payload = {
            "tool_family": self.tool_family,
            "source_kind": self.source_kind,
            "format_kind": self.format_kind,
            "field_signature": self.field_signature,
            "event_kind_set": self.event_kind_set,
            "observed_values": self.observed_values,
            "database_schema_digest": self.database_schema_digest,
            "timestamp_unit": self.timestamp_unit,
            "capability_flags": self.capability_flags,
        }
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def has_field(self, path: str) -> bool:
        return any(item_path == path for item_path, _ in self.field_signature) or any(
            item_path == path for item_path, _ in self.observed_values
        )

    def field_type(self, path: str) -> Optional[str]:
        for item_path, type_name in self.field_signature:
            if item_path == path:
                return type_name
        return None

    def values_for(self, path: str) -> Tuple[str, ...]:
        for item_path, values in self.observed_values:
            if item_path == path:
                return values
        return ()


def build_fingerprint(
    tool_family: str,
    source_kind: str,
    fields: Mapping[str, str],
    *,
    format_kind: str = "unknown",
    event_kinds: Sequence[str] = (),
    observed_values: Optional[Mapping[str, Sequence[str]]] = None,
    database_schema_digest: Optional[str] = None,
    timestamp_unit: str = "unknown",
    capabilities: Sequence[str] = (),
    source_generation: Optional[str] = None,
    schema_digest: Optional[str] = None,
) -> SourceFingerprint:
    """Build a deterministic fingerprint from field names and primitive types."""

    normalized_values = observed_values or {}
    return SourceFingerprint(
        tool_family=tool_family,
        source_kind=source_kind,
        format_kind=format_kind,
        field_signature=tuple(sorted((path, type_name) for path, type_name in fields.items())),
        event_kind_set=tuple(sorted(set(event_kinds))),
        observed_values=tuple(
            sorted(
                (path, tuple(sorted(set(values))))
                for path, values in normalized_values.items()
            )
        ),
        database_schema_digest=database_schema_digest,
        timestamp_unit=timestamp_unit,
        capability_flags=tuple(sorted(set(capabilities))),
        source_generation=source_generation,
        schema_digest=schema_digest or "",
    )
