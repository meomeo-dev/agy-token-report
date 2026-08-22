"""Shared typed primitives for all collector model layers.

The module deliberately uses only the Python standard library.  Tool-specific
models live in the layer directories and may add source attributes, but the
shared types define the cross-tool vocabulary and privacy boundary.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Mapping, Optional, Tuple


def _check_non_negative(name: str, value: Optional[int]) -> None:
    if value is not None and value < 0:
        raise ValueError(f"{name} must be non-negative")


def _check_non_empty(name: str, value: str) -> None:
    if not value:
        raise ValueError(f"{name} must not be empty")


@dataclass(frozen=True)
class TokenUsage:
    """Raw provider-reported token buckets; ``None`` means unavailable."""

    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    cache_read_tokens: Optional[int] = None
    cache_write_tokens: Optional[int] = None
    reasoning_tokens: Optional[int] = None

    def __post_init__(self) -> None:
        for name, value in self.__dict__.items():
            _check_non_negative(name, value)


@dataclass(frozen=True)
class CostObservation:
    """A cost value with enough provenance to support later re-pricing."""

    amount: Optional[float] = None
    currency: str = "USD"
    basis: str = "unknown"
    estimated: bool = False
    complete: Optional[bool] = None
    pricing_source: Optional[str] = None
    pricing_version: Optional[str] = None


@dataclass(frozen=True)
class ActivityMetrics:
    """Non-content activity measures extracted from a source record."""

    duration_ms: Optional[int] = None
    loc_added: Optional[int] = None
    loc_removed: Optional[int] = None
    error_count: Optional[int] = None
    retry_count: Optional[int] = None

    def __post_init__(self) -> None:
        for name, value in self.__dict__.items():
            _check_non_negative(name, value)


@dataclass(frozen=True)
class DeviceIdentity:
    """Pseudonymous identity for one collector installation on a device."""

    device_key: str
    installation_key: Optional[str] = None
    first_seen_at: Optional[datetime] = None
    last_seen_at: Optional[datetime] = None
    device_status: str = "active"

    def __post_init__(self) -> None:
        _check_non_empty("device_key", self.device_key)
        if self.first_seen_at and self.last_seen_at:
            if self.last_seen_at < self.first_seen_at:
                raise ValueError("last_seen_at must not precede first_seen_at")


@dataclass(frozen=True)
class AccountRef:
    """Account identity after account-scoped HMAC projection.

    ``account_key='unknown'`` and ``account_status='unknown'`` are the explicit
    representation for a source that cannot identify an account.
    """

    account_key: str
    account_namespace: str
    provider: str
    account_status: str = "identified"

    def __post_init__(self) -> None:
        _check_non_empty("account_key", self.account_key)
        _check_non_empty("account_namespace", self.account_namespace)
        _check_non_empty("provider", self.provider)


@dataclass(frozen=True)
class ToolInstallationRef:
    """A tool/configuration instance, distinct from both device and account."""

    installation_key: str
    device_key: str
    tool: str
    provider: Optional[str] = None
    installation_version: Optional[str] = None
    first_seen_at: Optional[datetime] = None
    last_seen_at: Optional[datetime] = None
    installation_status: str = "active"

    def __post_init__(self) -> None:
        for name, value in (
            ("installation_key", self.installation_key),
            ("device_key", self.device_key),
            ("tool", self.tool),
        ):
            _check_non_empty(name, value)
        if self.first_seen_at and self.last_seen_at:
            if self.last_seen_at < self.first_seen_at:
                raise ValueError("last_seen_at must not precede first_seen_at")


@dataclass(frozen=True)
class DeviceAccountBinding:
    """Time-varying many-to-many relationship between a device and an account."""

    binding_key: str
    device_key: str
    account_key: str
    provider: str
    tool: str
    valid_from: datetime
    tool_installation_key: Optional[str] = None
    valid_to: Optional[datetime] = None
    first_seen_at: Optional[datetime] = None
    last_seen_at: Optional[datetime] = None
    source_quality: str = "observed"
    binding_status: str = "active"
    account_namespace: Optional[str] = None

    def __post_init__(self) -> None:
        for name, value in (
            ("binding_key", self.binding_key),
            ("device_key", self.device_key),
            ("account_key", self.account_key),
            ("provider", self.provider),
            ("tool", self.tool),
        ):
            _check_non_empty(name, value)
        if self.valid_to and self.valid_to < self.valid_from:
            raise ValueError("valid_to must not precede valid_from")
        if self.first_seen_at and self.last_seen_at:
            if self.last_seen_at < self.first_seen_at:
                raise ValueError("last_seen_at must not precede first_seen_at")


@dataclass(frozen=True)
class ToolEvent:
    """A content-free tool event; arguments and results are intentionally absent."""

    position: int
    tool_class: str
    tool_name: Optional[str] = None

    def __post_init__(self) -> None:
        _check_non_negative("position", self.position)


@dataclass(frozen=True)
class SourceReference:
    """Local source identity and cursor context.

    ``local_locator`` and fingerprints never leave the device.  Related
    fingerprints cover sidecars such as SQLite WAL/journal files.
    """

    source_kind: str
    source_key: str
    source_schema_version: Optional[str] = None
    source_generation: Optional[str] = None
    local_locator: Optional[str] = None
    fingerprint: Optional[str] = None
    related_fingerprints: Tuple[str, ...] = ()


@dataclass(frozen=True)
class SourceCursor:
    """Durable source position independent from parser and model versions."""

    cursor_key: str
    provider: str
    source_key: str
    source_generation: str
    position: Mapping[str, Any] = field(default_factory=dict)
    fingerprint_digest: Optional[str] = None
    updated_at: Optional[datetime] = None

    def __post_init__(self) -> None:
        for name, value in (
            ("cursor_key", self.cursor_key),
            ("provider", self.provider),
            ("source_key", self.source_key),
            ("source_generation", self.source_generation),
        ):
            _check_non_empty(name, value)


@dataclass(frozen=True)
class CollectionRun:
    """Provider/source execution summary persisted by the local runtime."""

    run_id: str
    provider: str
    status: str
    started_at: datetime
    source_key: Optional[str] = None
    finished_at: Optional[datetime] = None
    discovered_count: int = 0
    parsed_count: int = 0
    accepted_count: int = 0
    rejected_count: int = 0
    error_count: int = 0
    diagnostic_codes: Tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for name, value in (
            ("run_id", self.run_id),
            ("provider", self.provider),
            ("status", self.status),
        ):
            _check_non_empty(name, value)
        for name, value in (
            ("discovered_count", self.discovered_count),
            ("parsed_count", self.parsed_count),
            ("accepted_count", self.accepted_count),
            ("rejected_count", self.rejected_count),
            ("error_count", self.error_count),
        ):
            _check_non_negative(name, value)
        if self.finished_at and self.finished_at < self.started_at:
            raise ValueError("finished_at must not precede started_at")


@dataclass(frozen=True)
class SourceRecord:
    """Provider-specific record before canonical projection."""

    source_record_id: str
    source: SourceReference
    event_time: Optional[datetime] = None
    observed_at: Optional[datetime] = None
    session_id: Optional[str] = None
    model_name: Optional[str] = None
    usage: TokenUsage = field(default_factory=TokenUsage)


@dataclass(frozen=True)
class PrivacyProfile:
    """Field-level egress policy for one tool."""

    tool: str
    policy_version: str
    keep_fields: Tuple[str, ...] = ()
    hmac_fields: Tuple[str, ...] = ()
    redact_fields: Tuple[str, ...] = ()
    drop_fields: Tuple[str, ...] = ()
    local_only_fields: Tuple[str, ...] = ()
    hmac_targets: Mapping[str, str] = field(default_factory=dict)
    hmac_scopes: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.tool:
            raise ValueError("tool must not be empty")
        if not self.policy_version:
            raise ValueError("policy_version must not be empty")
        action_groups = (
            self.keep_fields,
            self.hmac_fields,
            self.redact_fields,
            self.drop_fields,
            self.local_only_fields,
        )
        for index, fields in enumerate(action_groups):
            for other_fields in action_groups[index + 1 :]:
                overlap = set(fields) & set(other_fields)
                if overlap:
                    names = ", ".join(sorted(overlap))
                    raise ValueError("privacy actions overlap: %s" % names)
        hmac_field_set = set(self.hmac_fields)
        for mapping_name, mapping in (
            ("hmac_targets", self.hmac_targets),
            ("hmac_scopes", self.hmac_scopes),
        ):
            unknown = set(mapping) - hmac_field_set
            if unknown:
                names = ", ".join(sorted(unknown))
                raise ValueError("%s contains non-HMAC fields: %s" % (mapping_name, names))
            if any(not str(value) for value in mapping.values()):
                raise ValueError("%s values must not be empty" % mapping_name)
        targets = [self.hmac_targets.get(name, name) for name in self.hmac_fields]
        if len(targets) != len(set(targets)):
            raise ValueError("HMAC target fields must be unique")


@dataclass(frozen=True)
class ModelProjectionVersions:
    """Independent contract versions carried by an event projection."""

    source_model_version: str = "unknown"
    canonical_schema_version: str = "raw_event_v1"
    privacy_policy_version: str = "unknown"
    storage_schema_version: str = "unknown"
    analytical_projection_version: str = "unknown"
    registry_revision: str = "unknown"

    def __post_init__(self) -> None:
        for name, value in self.__dict__.items():
            _check_non_empty(name, value)


@dataclass(frozen=True)
class RawAttributeEvent:
    """Canonical event preserving safe source attributes without message text."""

    event_id: str
    event_version: int
    revision_hash: str
    event_type: str
    event_time: datetime
    observed_at: datetime
    device_id: str
    provider: str
    client: str
    source: SourceReference
    observation_mode: str
    parser_version: str
    model_versions: ModelProjectionVersions = field(
        default_factory=ModelProjectionVersions
    )
    model_selection_status: str = "unselected"
    account_key: str = "unknown"
    account_namespace: Optional[str] = None
    account_status: str = "unknown"
    tool_installation_key: Optional[str] = None
    binding_key: Optional[str] = None
    session_key: Optional[str] = None
    turn_key: Optional[str] = None
    project_key: Optional[str] = None
    model_name: Optional[str] = None
    usage: TokenUsage = field(default_factory=TokenUsage)
    cost: CostObservation = field(default_factory=CostObservation)
    activity: ActivityMetrics = field(default_factory=ActivityMetrics)
    attributes: Mapping[str, Any] = field(default_factory=dict)
    tool_events: Tuple[ToolEvent, ...] = ()

    @property
    def device_key(self) -> str:
        """Compatibility alias while callers migrate from ``device_id``."""

        return self.device_id


@dataclass(frozen=True)
class StorageEvent:
    """Hub/event-store representation after server-side validation."""

    event_key: str
    event_id: str
    event_version: int
    revision_hash: str
    provider: str
    client: str
    event_time: datetime
    source_quality: str
    extension_namespace: str
    model_versions: ModelProjectionVersions = field(
        default_factory=ModelProjectionVersions
    )
    model_selection_status: str = "unselected"
    device_key: str = "unknown"
    account_key: str = "unknown"
    account_namespace: Optional[str] = None
    account_status: str = "unknown"
    tool_installation_key: Optional[str] = None
    binding_key: Optional[str] = None
    extension_attributes: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class UsageFact:
    """Analysis-layer fact; all metrics remain derived from event storage."""

    event_key: str
    event_time: datetime
    device_key: str
    provider: str
    client: str
    model_name: Optional[str]
    project_key: Optional[str]
    usage: TokenUsage
    cost: CostObservation
    activity: ActivityMetrics
    source_quality: str
    model_versions: ModelProjectionVersions = field(
        default_factory=ModelProjectionVersions
    )
    model_selection_status: str = "unselected"
    account_key: str = "unknown"
    account_namespace: Optional[str] = None
    account_status: str = "unknown"
    tool_installation_key: Optional[str] = None
    binding_key: Optional[str] = None
