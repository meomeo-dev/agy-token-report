"""Runtime contracts shared by provider adapters and the local collector."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Optional, Protocol, Tuple

from src.model_registry import ModelSelection, SourceFingerprint
from src.models import RawAttributeEvent, SourceCursor, SourceReference

from .diagnostics import ParseDiagnostic


# These limits are byte limits, not character limits.  They are deliberately
# shared by projection, batching and transport so a lower layer cannot silently
# widen an upper-layer boundary.
MAX_EVENT_JSON_BYTES = 256 * 1024
MAX_BATCH_PLAINTEXT_BYTES = 4 * 1024 * 1024
MAX_COMPRESSED_BATCH_BYTES = 4 * 1024 * 1024
MAX_ENVELOPE_BYTES = 8 * 1024 * 1024
MAX_HTTP_REQUEST_BYTES = 32 * 1024 * 1024
MAX_HTTP_RESPONSE_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True)
class SourceBatch:
    """Safe events and the next source position produced by one adapter read."""

    provider: str
    source: SourceReference
    fingerprint: SourceFingerprint
    selection: ModelSelection
    events: Tuple[RawAttributeEvent, ...] = ()
    next_position: Mapping[str, Any] = field(default_factory=dict)
    position_upper_bound: Mapping[str, Any] = field(default_factory=dict)
    event_positions: Tuple[Mapping[str, Any], ...] = ()
    position_order: str = "numeric-lexicographic"
    diagnostics: Tuple[ParseDiagnostic, ...] = ()

    def __post_init__(self) -> None:
        if not self.provider:
            raise ValueError("provider must not be empty")
        if not self.source.source_key:
            raise ValueError("source.source_key must not be empty")
        if self.fingerprint.tool_family != self.provider:
            raise ValueError("fingerprint tool_family must match provider")
        if self.fingerprint.source_kind != self.source.source_kind:
            raise ValueError("fingerprint source_kind must match source")
        if self.selection.source_fingerprint_digest != self.fingerprint.digest:
            raise ValueError("selection fingerprint digest does not match batch")
        if not isinstance(self.next_position, Mapping):
            raise ValueError("next_position must be a mapping")
        if not isinstance(self.position_upper_bound, Mapping):
            raise ValueError("position_upper_bound must be a mapping")
        if not self.position_upper_bound:
            object.__setattr__(self, "position_upper_bound", dict(self.next_position))
        if self.event_positions and len(self.event_positions) != len(self.events):
            raise ValueError("event_positions must align with events")
        if self.position_order not in ("numeric-lexicographic", "opaque"):
            raise ValueError("unsupported position order")
        for position in self.event_positions:
            if not isinstance(position, Mapping):
                raise ValueError("event positions must be mappings")
        for diagnostic in self.diagnostics:
            if not isinstance(diagnostic, ParseDiagnostic):
                raise ValueError("batch diagnostics must be ParseDiagnostic values")


class ProviderAdapter(Protocol):
    """Read-only provider boundary consumed by CollectorRuntime."""

    name: str

    def discover_sources(self) -> Iterable[SourceReference]:
        ...

    def fingerprint_source(self, source: SourceReference) -> SourceFingerprint:
        ...

    def select_model(
        self,
        fingerprint: SourceFingerprint,
        *,
        allow_fallback: bool = False,
    ) -> ModelSelection:
        ...

    def read_incremental(
        self,
        source: SourceReference,
        cursor: Optional[SourceCursor],
        selection: ModelSelection,
    ) -> SourceBatch:
        ...


@dataclass(frozen=True)
class CollectionOptions:
    """Runtime policy that does not contain provider-specific paths or secrets."""

    allow_fallback: bool = False
    max_events_per_source: int = 1000
    stop_on_provider_error: bool = False

    def __post_init__(self) -> None:
        if self.max_events_per_source < 1:
            raise ValueError("max_events_per_source must be positive")


@dataclass(frozen=True)
class CollectionSummary:
    """In-memory summary returned after one adapter/provider run."""

    provider: str
    run_ids: Tuple[str, ...] = ()
    accepted_events: int = 0
    rejected_events: int = 0
    error_count: int = 0
    isolated: bool = False
    diagnostic_codes: Tuple[str, ...] = ()
