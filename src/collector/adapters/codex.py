"""Read-only Codex rollout JSONL cumulative usage adapter."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

from src.model_registry import SourceFingerprint, build_fingerprint
from src.models import RawAttributeEvent, SourceCursor, SourceReference, TokenUsage

from ..contracts import SourceBatch
from ..diagnostics import ParseDiagnostic, utc_now
from .jsonl import (
    DEFAULT_MAX_RECORDS,
    bounded_int,
    merge_field_types,
    opaque_key,
    parse_datetime,
    read_jsonl,
    revision_digest,
    validate_cursor,
)
from .jsonl_base import JsonlAdapterBase, JsonlAdapterConfig


PARSER_VERSION = "codex-token-count-v1"


@dataclass(frozen=True)
class CodexAdapterConfig:
    root: Path
    device_key: str
    install_secret: bytes
    tool_installation_key: Optional[str] = None
    max_records: int = DEFAULT_MAX_RECORDS
    # Rollout metadata can precede the first token_count by dozens of records.
    # Keep the probe bounded while covering a realistic initial turn.
    probe_lines: int = 512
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


class CodexAdapter(JsonlAdapterBase):
    name = "codex"
    source_schema_version = "codex-rollout-jsonl-v1"
    source_namespace = "codex"

    def __init__(self, config: CodexAdapterConfig, **kwargs: Any) -> None:
        super().__init__(config.to_jsonl(), **kwargs)

    def fingerprint_source(self, source: SourceReference) -> SourceFingerprint:
        path = self._path_for_source(source)
        result = read_jsonl(path, max_records=self.config.probe_lines)
        records = tuple(item[2] for item in result.records)
        fields = merge_field_types(
            records,
            {
                "type": ("type",),
                "timestamp": ("timestamp",),
                "payload.type": ("payload", "type"),
                "payload.info.last_token_usage": (
                    "payload", "info", "last_token_usage"
                ),
                "payload.info.total_token_usage": (
                    "payload", "info", "total_token_usage"
                ),
                "payload.info.model_context_window": (
                    "payload", "info", "model_context_window"
                ),
                "payload.info.total_token_usage.input_tokens": (
                    "payload", "info", "total_token_usage", "input_tokens"
                ),
                "payload.info.total_token_usage.output_tokens": (
                    "payload", "info", "total_token_usage", "output_tokens"
                ),
            },
        )
        kinds = tuple(
            sorted(
                {
                    payload_type
                    for record in records
                    for payload_type in (_payload_type(record),)
                    if payload_type is not None
                }
            )
        )
        observed = {"payload.type": kinds} if kinds else None
        fingerprint = build_fingerprint(
            self.name,
            "jsonl",
            fields,
            format_kind="append_jsonl",
            event_kinds=("token_count",) if "token_count" in kinds else (),
            observed_values=observed,
            timestamp_unit="iso8601",
            capabilities=("byte_offset", "cumulative", "usage_coverage"),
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
        events = []
        event_positions = []
        diagnostics = []
        if result.malformed_count:
            diagnostics.append(_partial(source, "malformed_jsonl"))
        for index, (start, _end, record) in enumerate(result.records):
            if _payload_type(record) != "token_count":
                continue
            event = self._event_for_record(source, selection, record, start, observed_at)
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
        payload = record.get("payload")
        info = payload.get("info") if isinstance(payload, Mapping) else None
        if not isinstance(info, Mapping):
            return None
        cumulative = _usage_mapping(info.get("total_token_usage"))
        last = _usage_mapping(info.get("last_token_usage"))
        if cumulative is None and last is None:
            return None
        event_time = parse_datetime(record.get("timestamp"))
        if event_time is None:
            return None
        usage_source = last or cumulative or {}
        account_resolution = self._account_resolution(dict(record))
        account_id = account_resolution.identity
        source_path = self._path_for_source(source)
        session_id = _first_string(
            record.get("session_id"),
            payload.get("session_id") if isinstance(payload, Mapping) else None,
            source_path.stem,
        )
        turn_id = _first_string(
            payload.get("turn_id") if isinstance(payload, Mapping) else None,
            record.get("turn_id"),
        )
        call_id = _first_string(
            payload.get("call_id") if isinstance(payload, Mapping) else None,
            record.get("call_id"),
        )
        record_id = _first_string(record.get("id"), turn_id, call_id, str(offset))
        model_name = _first_string(
            info.get("model"),
            payload.get("model") if isinstance(payload, Mapping) else None,
        )
        context_window = bounded_int(info.get("model_context_window"))
        coverage = {
            "model_context_window": context_window,
            "total_tokens": (cumulative or {}).get("total_tokens"),
        }
        coverage = {key: value for key, value in coverage.items() if value is not None}
        attributes: Dict[str, Any] = {
            "event_type": "token_count",
            "account_id": account_id,
            "installation_id": str(source_path),
            "session_id": session_id,
            "turn_id": turn_id,
            "call_id": call_id,
            "model_provider": _first_string(info.get("model_provider")),
            "cwd": _first_string(info.get("cwd")),
            "forked_from_id": _first_string(info.get("forked_from_id")),
            "cumulative_usage": cumulative or {},
            "last_token_usage": last or {},
            "coverage": coverage,
        }
        attributes = {key: value for key, value in attributes.items() if value is not None}
        identity = (source.source_generation or "unknown") + ":" + record_id
        event_id = opaque_key(self.config.install_secret, "codex-event", identity)
        revision = revision_digest(
            {
                "record": opaque_key(self.config.install_secret, "codex-record", record_id),
                "last": last,
                "cumulative": cumulative,
                "context_window": context_window,
                "model": model_name,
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
            client="codex",
            source=source,
            observation_mode="cumulative",
            parser_version=PARSER_VERSION,
            model_versions=selection.model_versions,
            model_selection_status=selection.status,
            account_namespace=account_resolution.namespace or ("openai" if account_id else None),
            account_status=account_resolution.status,
            tool_installation_key=self.tool_installation_key,
            model_name=model_name,
            usage=TokenUsage(
                input_tokens=usage_source.get("input_tokens"),
                output_tokens=usage_source.get("output_tokens"),
                cache_read_tokens=usage_source.get("cached_input_tokens"),
                reasoning_tokens=usage_source.get("reasoning_output_tokens"),
            ),
            attributes=attributes,
        )


def _payload_type(record: Mapping[str, Any]) -> Optional[str]:
    payload = record.get("payload")
    if record.get("type") != "event_msg" or not isinstance(payload, Mapping):
        return None
    value = payload.get("type")
    return value if isinstance(value, str) else None


def _usage_mapping(value: Any) -> Optional[Dict[str, int]]:
    if not isinstance(value, Mapping):
        return None
    names = (
        "input_tokens",
        "cached_input_tokens",
        "output_tokens",
        "reasoning_output_tokens",
        "total_tokens",
    )
    result = {
        name: token
        for name in names
        for token in (bounded_int(value.get(name)),)
        if token is not None
    }
    return result or None


def _first_string(*values: Any) -> Optional[str]:
    return next((value for value in values if isinstance(value, str) and value), None)


def _partial(source: SourceReference, detail: str) -> ParseDiagnostic:
    return ParseDiagnostic(
        provider="codex",
        source_key=source.source_key,
        code="partial_parse",
        detail=detail,
    )
