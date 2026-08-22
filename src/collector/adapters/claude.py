"""Read-only Claude Code JSONL usage adapter."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

from src.model_registry import SourceFingerprint, build_fingerprint
from src.models import ActivityMetrics, CostObservation, RawAttributeEvent, SourceCursor
from src.models import SourceReference, TokenUsage

from ..contracts import SourceBatch
from ..diagnostics import ParseDiagnostic, utc_now
from .jsonl import (
    DEFAULT_MAX_RECORDS,
    DEFAULT_PROBE_LINES,
    bounded_float,
    bounded_int,
    merge_field_types,
    opaque_key,
    parse_datetime,
    read_jsonl,
    revision_digest,
    validate_cursor,
)
from .jsonl_base import JsonlAdapterBase, JsonlAdapterConfig


PARSER_VERSION = "claude-jsonl-usage-v1"


@dataclass(frozen=True)
class ClaudeAdapterConfig:
    """Local Claude Code journal configuration."""

    root: Path
    device_key: str
    install_secret: bytes
    tool_installation_key: Optional[str] = None
    max_records: int = DEFAULT_MAX_RECORDS
    probe_lines: int = DEFAULT_PROBE_LINES
    account_resolver: Any = None

    def to_jsonl(self) -> JsonlAdapterConfig:
        return JsonlAdapterConfig(
            roots=(Path(self.root),),
            device_key=self.device_key,
            install_secret=self.install_secret,
            tool_installation_key=self.tool_installation_key,
            max_records=self.max_records,
            probe_lines=self.probe_lines,
            account_resolver=self.account_resolver,
        )


class ClaudeAdapter(JsonlAdapterBase):
    name = "claude"
    source_schema_version = "claude-jsonl-v1"
    source_namespace = "claude"

    def __init__(self, config: ClaudeAdapterConfig, **kwargs: Any) -> None:
        super().__init__(config.to_jsonl(), **kwargs)

    def fingerprint_source(self, source: SourceReference) -> SourceFingerprint:
        path = self._path_for_source(source)
        result = read_jsonl(
            path,
            max_records=self.config.probe_lines,
        )
        records = tuple(item[2] for item in result.records)
        paths = {
            "type": ("type",),
            "uuid": ("uuid",),
            "parentUuid": ("parentUuid",),
            "sessionId": ("sessionId",),
            "timestamp": ("timestamp",),
            "cwd": ("cwd",),
            "gitBranch": ("gitBranch",),
            "isSidechain": ("isSidechain",),
            "agentId": ("agentId",),
            "message.id": ("message", "id"),
            "message.model": ("message", "model"),
            "message.role": ("message", "role"),
            "message.stop_reason": ("message", "stop_reason"),
            "message.usage.input_tokens": ("message", "usage", "input_tokens"),
            "message.usage.output_tokens": ("message", "usage", "output_tokens"),
            "message.usage.cache_creation_input_tokens": (
                "message", "usage", "cache_creation_input_tokens"
            ),
            "message.usage.cache_read_input_tokens": (
                "message", "usage", "cache_read_input_tokens"
            ),
            "message.usage.cache_creation.ephemeral_5m_input_tokens": (
                "message", "usage", "cache_creation", "ephemeral_5m_input_tokens"
            ),
            "message.usage.cache_creation.ephemeral_1h_input_tokens": (
                "message", "usage", "cache_creation", "ephemeral_1h_input_tokens"
            ),
        }
        fields = merge_field_types(records, paths)
        if records:
            fields.setdefault("message.usage", "mapping")
        fingerprint = build_fingerprint(
            self.name,
            "jsonl",
            fields,
            format_kind="append_jsonl",
            event_kinds=("assistant_usage",) if "message.usage" in fields else (),
            timestamp_unit="iso8601",
            capabilities=("byte_offset", "delta", "usage"),
            source_generation=source.source_generation,
        )
        self._fingerprints[source.source_key] = fingerprint
        return fingerprint

    def read_incremental(
        self,
        source: SourceReference,
        cursor: Optional[SourceCursor],
        selection,
    ) -> SourceBatch:
        fingerprint = self._fingerprints.get(source.source_key)
        if fingerprint is None:
            fingerprint = self.fingerprint_source(source)
        path = self._path_for_source(source)
        offset = validate_cursor(cursor, source, self.name)
        result = read_jsonl(
            path,
            offset=offset,
            max_records=self.config.max_records,
        )
        observed_at = utc_now()
        events = []
        event_positions = []
        diagnostics = []
        if result.malformed_count:
            diagnostics.append(
                ParseDiagnostic(
                    provider=self.name,
                    source_key=source.source_key,
                    code="partial_parse",
                    detail="malformed_jsonl",
                )
            )
        for index, (start, _end, record) in enumerate(result.records):
            message = record.get("message")
            if not isinstance(message, Mapping):
                continue
            usage = message.get("usage")
            if not isinstance(usage, Mapping):
                continue
            if message.get("role") not in (None, "assistant"):
                continue
            event = self._event_for_record(
                source, selection, record, start, observed_at
            )
            if event is None:
                diagnostics.append(
                    ParseDiagnostic(
                        provider=self.name,
                        source_key=source.source_key,
                        code="partial_parse",
                        detail="usage_record_rejected",
                        record_index=index,
                    )
                )
                continue
            events.append(event)
            event_positions.append({"byte_offset": start})
        return SourceBatch(
            provider=self.name,
            source=source,
            fingerprint=fingerprint,
            selection=selection,
            events=tuple(events),
            next_position={"byte_offset": result.next_offset},
            position_upper_bound={"byte_offset": result.upper_bound},
            event_positions=tuple(event_positions),
            diagnostics=tuple(diagnostics),
        )

    def _event_for_record(
        self,
        source: SourceReference,
        selection,
        record: Mapping[str, Any],
        offset: int,
        observed_at,
    ) -> Optional[RawAttributeEvent]:
        message = record.get("message")
        if not isinstance(message, Mapping):
            return None
        usage = message.get("usage")
        if not isinstance(usage, Mapping):
            return None
        role = message.get("role")
        if role not in (None, "assistant"):
            return None
        buckets = {
            "input_tokens": bounded_int(usage.get("input_tokens")),
            "output_tokens": bounded_int(usage.get("output_tokens")),
            "cache_read_tokens": bounded_int(usage.get("cache_read_input_tokens")),
            "cache_write_tokens": bounded_int(
                usage.get("cache_creation_input_tokens")
            ),
        }
        if not any(value is not None for value in buckets.values()):
            return None
        event_time = parse_datetime(record.get("timestamp"))
        if event_time is None:
            return None
        message_id = _string_or_none(message.get("id"))
        record_id = message_id or _string_or_none(record.get("uuid")) or str(offset)
        account_resolution = self._account_resolution(dict(record))
        account_id = account_resolution.identity
        installation_id = str(self._path_for_source(source))
        session_id = _string_or_none(record.get("sessionId") or record.get("session_id"))
        parent_uuid = _string_or_none(record.get("parentUuid"))
        model_name = _string_or_none(message.get("model"))
        cache_creation = usage.get("cache_creation")
        if not isinstance(cache_creation, Mapping):
            cache_creation = {}
        cache_breakdown = {
            "ephemeral_5m_input_tokens": bounded_int(
                cache_creation.get("ephemeral_5m_input_tokens")
            ),
            "ephemeral_1h_input_tokens": bounded_int(
                cache_creation.get("ephemeral_1h_input_tokens")
            ),
        }
        cache_breakdown = {
            key: value for key, value in cache_breakdown.items() if value is not None
        }
        attributes: Dict[str, Any] = {
            "message_id": message_id,
            "account_id": account_id,
            "installation_id": installation_id,
            "session_id": session_id,
            "parent_uuid": parent_uuid,
            "cwd": _string_or_none(record.get("cwd")),
            "git_branch": _string_or_none(record.get("gitBranch")),
            "role": _string_or_none(role),
            "stop_reason": _string_or_none(message.get("stop_reason")),
            "is_sidechain": bool(record.get("isSidechain", False)),
            "speed": _string_or_none(usage.get("speed")),
            "cache_creation_breakdown": cache_breakdown,
            "content_kinds": (),
            "mcp_tool_names": (),
        }
        attributes = {key: value for key, value in attributes.items() if value is not None}
        identity = source.source_generation + ":" + record_id
        event_id = opaque_key(self.config.install_secret, "claude-event", identity)
        revision = revision_digest(
            {
                "record": opaque_key(self.config.install_secret, "claude-record", record_id),
                "model": model_name,
                "usage": buckets,
                "stop": _string_or_none(message.get("stop_reason")),
                "cache_creation_breakdown": cache_breakdown,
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
            client="claude-code",
            source=source,
            observation_mode="delta",
            parser_version=PARSER_VERSION,
            model_versions=selection.model_versions,
            model_selection_status=selection.status,
            account_namespace=account_resolution.namespace or ("anthropic" if account_id else None),
            account_status=account_resolution.status,
            tool_installation_key=self.tool_installation_key,
            model_name=model_name,
            usage=TokenUsage(**buckets),
            cost=CostObservation(
                amount=bounded_float(record.get("cost")),
                basis="provider_reported" if record.get("cost") is not None else "unknown",
            ),
            activity=ActivityMetrics(),
            attributes=attributes,
        )


def _string_or_none(value: Any) -> Optional[str]:
    return value if isinstance(value, str) and value else None
