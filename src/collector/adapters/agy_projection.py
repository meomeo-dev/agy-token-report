"""Antigravity source-record construction and safe event revision helpers."""

from __future__ import annotations

import dataclasses
import hashlib
import hmac
import json
from datetime import datetime
from typing import Dict, Mapping, Optional

from src.model_registry import ModelSelection
from src.models import SourceReference, TokenUsage
from src.models.source import AgySourceRecord

from .agy_account import AccountResolution
from .agy_wire import first_varint


def build_source_record(
    *,
    source: SourceReference,
    conversation_id: str,
    workspace_uri: Optional[str],
    role_name: Optional[str],
    account: AccountResolution,
    installation_id: str,
    idx: int,
    ordinal: int,
    step_type: int,
    status: int,
    usage_message: Mapping,
    started_at: datetime,
    finished_at: Optional[datetime],
    observed_at: datetime,
) -> Optional[AgySourceRecord]:
    buckets = usage_buckets(usage_message)
    primary = (
        buckets.get("uncached_input_tokens", 0),
        buckets.get("cache_read_tokens", 0),
        buckets.get("output_tokens", 0),
    )
    if not any(primary):
        return None
    usage = TokenUsage(
        input_tokens=buckets.get("uncached_input_tokens"),
        output_tokens=buckets.get("output_tokens"),
        cache_read_tokens=buckets.get("cache_read_tokens"),
        reasoning_tokens=buckets.get("reasoning_tokens"),
    )
    return AgySourceRecord(
        source_record_id="step:%s:%s" % (idx, ordinal),
        source=source,
        event_time=started_at,
        observed_at=observed_at,
        session_id=conversation_id,
        usage=usage,
        account_id=account.identity,
        installation_id=installation_id,
        conversation_id=conversation_id,
        workspace_uri=workspace_uri,
        role_name=role_name,
        role_category=role_category(role_name),
        agent_id=role_name,
        model_id=first_varint(usage_message, 1),
        step_index=idx,
        request_started_at=started_at.timestamp(),
        request_finished_at=finished_at.timestamp() if finished_at else None,
        step_type=step_type,
        step_status=status,
        account_resolution=account.quality,
        raw_token_fields=buckets,
    )


def usage_buckets(message: Mapping) -> Dict[str, Optional[int]]:
    return {
        "uncached_input_tokens": first_varint(message, 2),
        "output_tokens": first_varint(message, 3),
        "cache_read_tokens": first_varint(message, 5),
        "provider_field_6": first_varint(message, 6),
        "reasoning_tokens": first_varint(message, 9),
        "response_tokens": first_varint(message, 10),
    }


def event_attributes(record: AgySourceRecord) -> Dict[str, object]:
    attributes: Dict[str, object] = {
        "model_id": record.model_id,
        "raw_token_fields": dict(record.raw_token_fields),
        "step_index": record.step_index,
        "step_type": record.step_type,
        "step_status": record.step_status,
        "role_category": record.role_category,
        "account_resolution": record.account_resolution,
        "installation_id": record.installation_id,
        "conversation_id": record.conversation_id,
    }
    optional = {
        "account_id": record.account_id,
        "workspace_uri": record.workspace_uri,
        "role_name": record.role_name,
        "agent_id": record.agent_id,
    }
    attributes.update((key, value) for key, value in optional.items() if value is not None)
    return attributes


def revision_hash(
    record: AgySourceRecord,
    selection: ModelSelection,
    secret: bytes,
) -> str:
    identity_values = {
        "account": record.account_id,
        "workspace": record.workspace_uri,
        "role": record.role_name,
    }
    identity_hashes = {
        key: opaque_key(secret, "revision-" + key, value)
        for key, value in identity_values.items()
        if value is not None
    }
    payload = {
        "event_time": record.event_time.isoformat() if record.event_time else None,
        "usage": dataclasses.asdict(record.usage),
        "raw_token_fields": dict(record.raw_token_fields),
        "model_id": record.model_id,
        "step_index": record.step_index,
        "step_type": record.step_type,
        "step_status": record.step_status,
        "role_category": record.role_category,
        "account_resolution": record.account_resolution,
        "identity_hashes": identity_hashes,
        "model_versions": dataclasses.asdict(selection.model_versions),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def duration_ms(started_at: Optional[float], finished_at: Optional[float]) -> Optional[int]:
    if started_at is None or finished_at is None or finished_at < started_at:
        return None
    return max(0, round((finished_at - started_at) * 1000))


def role_category(role_name: Optional[str]) -> str:
    value = (role_name or "").lower()
    categories = (
        (("main root", "orchestrator"), "main_orchestrator"),
        (("qa", "gatekeeper", "tester"), "qa_gatekeeper"),
        (("reviewer", "auditor", "coverage"), "reviewer_auditor"),
        (("pm", "product", "ux"), "product_manager"),
        (("author",), "sprint_author"),
        (("dev", "engineer", "architecture"), "senior_dev"),
    )
    for terms, category in categories:
        if any(term in value for term in terms):
            return category
    return "unknown"


def opaque_key(secret: bytes, namespace: str, value: str) -> str:
    message = (namespace + "\x1f" + value).encode("utf-8")
    return "hmac:" + hmac.new(secret, message, hashlib.sha256).hexdigest()
