"""Read-only Pi append-only JSONL usage adapter."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

from src.model_registry import SourceFingerprint, build_fingerprint
from src.models import CostObservation, RawAttributeEvent, SourceCursor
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
    parse_unix_milliseconds,
    read_jsonl,
    revision_digest,
    validate_cursor,
)
from .jsonl_base import JsonlAdapterBase, JsonlAdapterConfig


PARSER_VERSION = "pi-jsonl-usage-v2"


@dataclass(frozen=True)
class PiAdapterConfig:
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


class PiAdapter(JsonlAdapterBase):
    name = "pi"
    source_schema_version = "pi-jsonl-usage-v2"
    source_namespace = "pi"

    def __init__(self, config: PiAdapterConfig, **kwargs: Any) -> None:
        super().__init__(config.to_jsonl(), **kwargs)

    def fingerprint_source(self, source: SourceReference) -> SourceFingerprint:
        result = read_jsonl(
            self._path_for_source(source),
            max_records=self.config.probe_lines,
        )
        records = tuple(item[2] for item in result.records)
        fields = merge_field_types(
            records,
            {
                "type": ("type",),
                "id": ("id",),
                "parentId": ("parentId",),
                "message.provider": ("message", "provider"),
                "message.model": ("message", "model"),
                "message.api": ("message", "api"),
                "message.role": ("message", "role"),
                "message.timestamp": ("message", "timestamp"),
                "message.responseId": ("message", "responseId"),
                "message.stopReason": ("message", "stopReason"),
                "message.rawStopReason": ("message", "rawStopReason"),
                "message.usage.input": ("message", "usage", "input"),
                "message.usage.output": ("message", "usage", "output"),
                "message.usage.reasoning": ("message", "usage", "reasoning"),
                "message.usage.cacheRead": ("message", "usage", "cacheRead"),
                "message.usage.cacheWrite": ("message", "usage", "cacheWrite"),
                "message.usage.totalTokens": ("message", "usage", "totalTokens"),
            },
        )
        entry_types = tuple(
            sorted(
                {
                    value
                    for record in records
                    for value in (record.get("type"),)
                    if isinstance(value, str) and len(value) <= 64
                }
            )
        )
        _add_normalized_fields(fields)
        fingerprint = build_fingerprint(
            self.name,
            "jsonl",
            fields,
            format_kind="append_jsonl",
            event_kinds=("message",) if "message" in entry_types else (),
            observed_values={"entry_type": entry_types} if entry_types else None,
            timestamp_unit="unix_milliseconds",
            capabilities=("byte_offset", "cost_buckets", "delta", "usage"),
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
        offset = validate_cursor(cursor, source, self.name)
        result = read_jsonl(
            self._path_for_source(source),
            offset=offset,
            max_records=self.config.max_records,
        )
        observed_at = utc_now()
        diagnostics = []
        events = []
        event_positions = []
        if result.malformed_count:
            diagnostics.append(_partial(source, None, "malformed_jsonl"))
        for index, (start, _end, record) in enumerate(result.records):
            if record.get("type") != "message":
                continue
            event = self._event_for_record(source, selection, record, start, observed_at)
            if event is None:
                message = record.get("message")
                if isinstance(message, Mapping) and isinstance(message.get("usage"), Mapping):
                    diagnostics.append(_partial(source, index, "usage_record_rejected"))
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
        if not isinstance(message, Mapping) or message.get("role") != "assistant":
            return None
        usage_data = message.get("usage")
        if not isinstance(usage_data, Mapping):
            return None
        usage = {
            "input_tokens": bounded_int(usage_data.get("input")),
            "output_tokens": bounded_int(usage_data.get("output")),
            "reasoning_tokens": bounded_int(usage_data.get("reasoning")),
            "cache_read_tokens": bounded_int(usage_data.get("cacheRead")),
            "cache_write_tokens": bounded_int(usage_data.get("cacheWrite")),
        }
        if not any(value is not None for value in usage.values()):
            return None
        event_time = parse_unix_milliseconds(message.get("timestamp"))
        if event_time is None:
            event_time = parse_unix_milliseconds(record.get("timestamp"))
        if event_time is None:
            return None
        entry_id = _first_string(record.get("id"), record.get("entryId"), str(offset))
        parent_entry_id = _first_string(record.get("parentId"), record.get("parent_id"))
        response_id = _first_string(message.get("responseId"))
        source_path = self._path_for_source(source)
        session_id = _first_string(
            record.get("sessionId"), record.get("session_id"), source_path.stem
        )
        account_resolution = self._account_resolution(dict(record))
        account_id = account_resolution.identity
        provider_id = _first_string(message.get("provider"))
        model_id = _first_string(message.get("model"))
        raw_cost = _cost_buckets(usage_data.get("cost"))
        attributes: Dict[str, Any] = {
            "entry_type": "message",
            "account_id": account_id,
            "installation_id": str(source_path.parent),
            "entry_id": entry_id,
            "parent_entry_id": parent_entry_id,
            "session_id": session_id,
            "message_id": _first_string(message.get("id")),
            "response_id": response_id,
            "parent_session_id": _first_string(record.get("parentSessionId")),
            "agent_id": _first_string(record.get("agentId")),
            "session_cwd": _first_string(record.get("cwd")),
            "provider_id": provider_id,
            "model_id": model_id,
            "api": _first_string(message.get("api")),
            "role": "assistant",
            "stop_reason": _first_string(message.get("stopReason")),
            "raw_stop_reason": _first_string(message.get("rawStopReason")),
            "thinking_level": _first_string(
                record.get("thinkingLevel"), message.get("thinkingLevel")
            ),
            "session_version": bounded_int(record.get("version")),
            "is_subagent": bool(record.get("isSubagent", False)),
            "raw_cost": raw_cost,
            "total_tokens": bounded_int(usage_data.get("totalTokens")),
            "tool_events": (),
        }
        attributes = {key: value for key, value in attributes.items() if value is not None}
        record_id = entry_id or response_id or str(offset)
        identity = (source.source_generation or "unknown") + ":" + record_id
        event_id = opaque_key(self.config.install_secret, "pi-event", identity)
        revision = revision_digest(
            {
                "record": opaque_key(self.config.install_secret, "pi-record", record_id),
                "provider": provider_id,
                "model": model_id,
                "api": attributes.get("api"),
                "usage": usage,
                "cost": raw_cost,
                "stop": attributes.get("stop_reason"),
            }
        )
        amount = raw_cost.get("total_cost")
        return RawAttributeEvent(
            event_id=event_id,
            event_version=1,
            revision_hash=revision,
            event_type="model_usage",
            event_time=event_time,
            observed_at=observed_at,
            device_id=self.config.device_key,
            provider=self.name,
            client="pi",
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
            usage=TokenUsage(**usage),
            cost=CostObservation(
                amount=amount,
                basis="provider_reported" if amount is not None else "unknown",
            ),
            attributes=attributes,
        )


def _add_normalized_fields(fields: Dict[str, str]) -> None:
    aliases = {
        "type": "entry_type",
        "message.provider": "provider_id",
        "message.model": "model_id",
        "message.api": "api",
        "message.usage.input": "usage.input",
        "message.timestamp": "timestamp",
    }
    for source, target in aliases.items():
        if source in fields:
            fields[target] = fields[source]


def _cost_buckets(value: Any) -> Dict[str, float]:
    if not isinstance(value, Mapping):
        return {}
    names = {
        "input": "input_cost",
        "output": "output_cost",
        "reasoning": "reasoning_cost",
        "cacheRead": "cache_read_cost",
        "cacheWrite": "cache_write_cost",
        "total": "total_cost",
    }
    return {
        target: amount
        for source, target in names.items()
        for amount in (bounded_float(value.get(source)),)
        if amount is not None
    }


def _first_string(*values: Any) -> Optional[str]:
    return next((value for value in values if isinstance(value, str) and value), None)


def _partial(
    source: SourceReference,
    index: Optional[int],
    detail: str,
) -> ParseDiagnostic:
    return ParseDiagnostic(
        provider="pi",
        source_key=source.source_key,
        code="partial_parse",
        detail=detail,
        record_index=index,
    )
