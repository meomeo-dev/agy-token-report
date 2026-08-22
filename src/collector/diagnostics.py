"""Safe diagnostics and collection-run persistence helpers."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional, Tuple

from src.models import CollectionRun


DIAGNOSTIC_CODES = (
    "not_installed",
    "empty_source",
    "permission_denied",
    "schema_mismatch",
    "partial_parse",
    "source_unavailable",
    "model_unknown",
    "model_ambiguous",
    "model_incompatible",
    "privacy_rejected",
    "cursor_commit_failed",
    "outbox_commit_failed",
    "batch_contract_mismatch",
    "cursor_invalid",
    "event_too_large",
    "quarantine_commit_failed",
    "flush_locked",
    "flush_lock_unavailable",
    "provider_error",
    "account_resolution_failed",
)

SCHEDULER_DIAGNOSTIC_CODES = (
    "scheduler_error",
    "lock_unavailable",
    "scheduler_disabled",
    "provider_error",
)


class StateCommitError(RuntimeError):
    """A local state mutation failed and was rolled back."""

    def __init__(self, code: str) -> None:
        if code not in ("cursor_commit_failed", "outbox_commit_failed"):
            raise ValueError("unsupported state commit code: %s" % code)
        super().__init__(code)
        self.code = code


class BatchContractError(ValueError):
    """An adapter returned a batch that does not match the selected source."""


@dataclass(frozen=True)
class ParseDiagnostic:
    """A content-free diagnostic record.

    detail is a stable code or count-like summary, never an exception
    message or source payload.
    """

    provider: str
    code: str
    source_key: Optional[str] = None
    severity: str = "warning"
    detail: Optional[str] = None
    record_index: Optional[int] = None

    def __post_init__(self) -> None:
        if not self.provider:
            raise ValueError("provider must not be empty")
        if self.code not in DIAGNOSTIC_CODES:
            raise ValueError("unsupported diagnostic code: %s" % self.code)
        if self.severity not in ("info", "warning", "error"):
            raise ValueError("unsupported diagnostic severity: %s" % self.severity)
        if self.record_index is not None and self.record_index < 0:
            raise ValueError("record_index must be non-negative")
        if self.detail is not None:
            object.__setattr__(self, "detail", self._sanitize_detail(self.detail))

    @property
    def safe_detail(self) -> Optional[str]:
        return self.detail

    @staticmethod
    def _sanitize_detail(value: object) -> str:
        # Diagnostics may be assembled by third-party adapters.  Keep only a
        # bounded, content-free token so an exception message or path cannot
        # become a durable control-plane leak.
        detail = str(value)
        lowered = detail.lower()
        sensitive_terms = (
            "prompt",
            "response",
            "content",
            "thinking",
            "command",
            "secret",
            "token",
            "credential",
            "password",
            "session",
            "message",
            "path",
            "cwd",
            "email",
            "hostname",
            "canary",
        )
        if any(term in lowered for term in sensitive_terms):
            return "redacted"
        if "/" in detail or "\\" in detail or "\n" in detail:
            return "redacted"
        safe = "".join(
            character if character.isalnum() or character in "._:-" else "_"
            for character in detail
        )
        return safe[:80]


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def normalize_scheduler_code(value: object) -> Optional[str]:
    """Keep scheduler control state to bounded diagnostic tokens."""

    if not isinstance(value, str) or not value or len(value) > 80:
        return None
    if not all(character.isalnum() or character in "._:-" for character in value):
        return None
    return value if value in DIAGNOSTIC_CODES + SCHEDULER_DIAGNOSTIC_CODES else None


def datetime_to_text(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value else None


def text_to_datetime(value: Optional[str]) -> Optional[datetime]:
    return datetime.fromisoformat(value) if value else None


class CollectionRunStore:
    """Persist content-free per-provider collection summaries."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection

    def ensure_schema(self) -> None:
        self.connection.execute(
            """CREATE TABLE IF NOT EXISTS collection_run (
                run_id TEXT PRIMARY KEY,
                provider TEXT NOT NULL,
                source_key TEXT,
                status TEXT NOT NULL,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                discovered_count INTEGER NOT NULL,
                parsed_count INTEGER NOT NULL,
                accepted_count INTEGER NOT NULL,
                rejected_count INTEGER NOT NULL,
                error_count INTEGER NOT NULL,
                diagnostic_codes TEXT NOT NULL
            )"""
        )

    def save(self, run: CollectionRun) -> None:
        import json

        self.connection.execute(
            """INSERT OR REPLACE INTO collection_run (
                run_id, provider, source_key, status, started_at, finished_at,
                discovered_count, parsed_count, accepted_count, rejected_count,
                error_count, diagnostic_codes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                run.run_id,
                run.provider,
                run.source_key,
                run.status,
                datetime_to_text(run.started_at),
                datetime_to_text(run.finished_at),
                run.discovered_count,
                run.parsed_count,
                run.accepted_count,
                run.rejected_count,
                run.error_count,
                json.dumps(run.diagnostic_codes, separators=(",", ":")),
            ),
        )

    def recent(self, limit: int = 50) -> Tuple[CollectionRun, ...]:
        import json

        if limit < 1:
            raise ValueError("limit must be positive")
        rows = self.connection.execute(
            """SELECT run_id, provider, source_key, status, started_at,
                finished_at, discovered_count, parsed_count, accepted_count,
                rejected_count, error_count, diagnostic_codes
                FROM collection_run ORDER BY started_at DESC LIMIT ?""",
            (limit,),
        ).fetchall()
        return tuple(
            CollectionRun(
                run_id=row[0],
                provider=row[1],
                source_key=row[2],
                status=row[3],
                started_at=text_to_datetime(row[4]),
                finished_at=text_to_datetime(row[5]),
                discovered_count=row[6],
                parsed_count=row[7],
                accepted_count=row[8],
                rejected_count=row[9],
                error_count=row[10],
                diagnostic_codes=tuple(json.loads(row[11])),
            )
            for row in rows
        )
