"""Scheduled collector ticks, safe local status, and launcher rendering."""

from __future__ import annotations

import html
import json
import random
import sqlite3
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Mapping, Optional, Tuple

from .cursor import open_state_database
from .diagnostics import (
    datetime_to_text,
    normalize_scheduler_code,
    text_to_datetime,
    utc_now,
)
from .lock import AdvisoryLock, LockUnavailable
from .outbox import transaction


SCHEDULER_STATUSES = (
    "success",
    "partial",
    "failed",
    "locked",
    "unavailable",
    "disabled",
)


@dataclass(frozen=True)
class SchedulerConfig:
    backend: str = "launchd"
    interval_seconds: int = 3600
    max_jitter_seconds: int = 300
    collector_version: str = "collector-runtime-v1"
    managed_executable_version: Optional[str] = None
    enabled: bool = True

    def __post_init__(self) -> None:
        if self.backend not in ("launchd", "systemd", "windows-task-scheduler"):
            raise ValueError("unsupported scheduler backend")
        if self.interval_seconds < 1 or self.max_jitter_seconds < 0:
            raise ValueError("scheduler intervals must be non-negative")
        if not self.collector_version:
            raise ValueError("collector_version must not be empty")


@dataclass(frozen=True)
class TickResult:
    status: str
    tick_id: Optional[str] = None
    jitter_seconds: int = 0
    summaries: Tuple[Any, ...] = ()
    error_code: Optional[str] = None

    def __post_init__(self) -> None:
        if self.status not in SCHEDULER_STATUSES:
            raise ValueError("unsupported scheduler status")
        if self.jitter_seconds < 0:
            raise ValueError("jitter_seconds must be non-negative")


class SchedulerStateStore:
    """Persist only bounded scheduler control-plane state."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection

    def ensure_schema(self) -> None:
        self.connection.execute(
            """CREATE TABLE IF NOT EXISTS scheduler_config (
                singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
                enabled INTEGER NOT NULL,
                backend TEXT NOT NULL,
                interval_seconds INTEGER NOT NULL,
                max_jitter_seconds INTEGER NOT NULL,
                collector_version TEXT NOT NULL,
                managed_executable_version TEXT
            )"""
        )
        self.connection.execute(
            """CREATE TABLE IF NOT EXISTS scheduler_tick (
                tick_id TEXT PRIMARY KEY,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                status TEXT NOT NULL,
                jitter_seconds INTEGER NOT NULL,
                provider_count INTEGER NOT NULL,
                accepted_count INTEGER NOT NULL,
                error_count INTEGER NOT NULL,
                diagnostic_codes TEXT NOT NULL
            )"""
        )
        self.connection.execute(
            """CREATE TABLE IF NOT EXISTS scheduler_provider_status (
                provider TEXT PRIMARY KEY,
                last_run_at TEXT,
                last_success_at TEXT,
                last_error_code TEXT,
                accepted_count INTEGER NOT NULL DEFAULT 0,
                error_count INTEGER NOT NULL DEFAULT 0
            )"""
        )

    def configure(self, config: SchedulerConfig) -> None:
        self.connection.execute(
            """INSERT INTO scheduler_config (
                singleton_id, enabled, backend, interval_seconds,
                max_jitter_seconds, collector_version,
                managed_executable_version
            ) VALUES (1, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(singleton_id) DO UPDATE SET
                enabled=excluded.enabled,
                backend=excluded.backend,
                interval_seconds=excluded.interval_seconds,
                max_jitter_seconds=excluded.max_jitter_seconds,
                collector_version=excluded.collector_version,
                managed_executable_version=excluded.managed_executable_version""",
            (
                int(config.enabled),
                config.backend,
                config.interval_seconds,
                config.max_jitter_seconds,
                config.collector_version,
                config.managed_executable_version,
            ),
        )

    def record_started(self, tick_id: str, started_at: datetime, jitter: int) -> None:
        with transaction(self.connection):
            self.connection.execute(
                """INSERT INTO scheduler_tick (
                    tick_id, started_at, status, jitter_seconds, provider_count,
                    accepted_count, error_count, diagnostic_codes
                ) VALUES (?, ?, 'failed', ?, 0, 0, 0, '[]')""",
                (tick_id, datetime_to_text(started_at), jitter),
            )

    def record_finished(
        self,
        tick_id: str,
        finished_at: datetime,
        status: str,
        summaries: Iterable[Any],
        error_code: Optional[str] = None,
    ) -> None:
        summaries = tuple(summaries)
        diagnostic_codes = []
        accepted = errors = 0
        with transaction(self.connection):
            for summary in summaries:
                accepted += int(getattr(summary, "accepted_events", 0))
                errors += int(getattr(summary, "error_count", 0))
                diagnostic_codes.extend(
                    normalize_scheduler_code(code)
                    for code in getattr(summary, "diagnostic_codes", ())
                )
                self._record_provider(summary, finished_at)
            if error_code:
                diagnostic_codes.append(normalize_scheduler_code(error_code))
            diagnostic_codes = sorted(set(code for code in diagnostic_codes if code))
            self.connection.execute(
                """UPDATE scheduler_tick SET finished_at=?, status=?,
                    provider_count=?, accepted_count=?, error_count=?,
                    diagnostic_codes=? WHERE tick_id=?""",
                (
                    datetime_to_text(finished_at),
                    status,
                    len(summaries),
                    accepted,
                    errors,
                    json.dumps(diagnostic_codes, separators=(",", ":")),
                    tick_id,
                ),
            )

    def _record_provider(self, summary: Any, finished_at: datetime) -> None:
        provider = getattr(summary, "provider", None)
        if not isinstance(provider, str) or not provider:
            return
        error_count = int(getattr(summary, "error_count", 0))
        error_code = None
        if error_count:
            codes = tuple(getattr(summary, "diagnostic_codes", ()))
            error_code = normalize_scheduler_code(codes[0]) if codes else "provider_error"
        self.connection.execute(
            """INSERT INTO scheduler_provider_status (
                provider, last_run_at, last_success_at, last_error_code,
                accepted_count, error_count
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(provider) DO UPDATE SET
                last_run_at=excluded.last_run_at,
                last_success_at=COALESCE(excluded.last_success_at,
                    scheduler_provider_status.last_success_at),
                last_error_code=excluded.last_error_code,
                accepted_count=excluded.accepted_count,
                error_count=excluded.error_count""",
            (
                provider,
                datetime_to_text(finished_at),
                datetime_to_text(finished_at) if not error_count else None,
                error_code,
                int(getattr(summary, "accepted_events", 0)),
                error_count,
            ),
        )

    def snapshot(self, pending_outbox_count: int, now: Optional[datetime] = None) -> Mapping[str, Any]:
        now = now or utc_now()
        config = self.connection.execute(
            """SELECT enabled, backend, interval_seconds, max_jitter_seconds,
                      collector_version, managed_executable_version
                 FROM scheduler_config WHERE singleton_id=1"""
        ).fetchone()
        latest = self.connection.execute(
            """SELECT tick_id, started_at, finished_at, status, jitter_seconds,
                      provider_count, accepted_count, error_count, diagnostic_codes
                 FROM scheduler_tick ORDER BY started_at DESC LIMIT 1"""
        ).fetchone()
        providers = {}
        for row in self.connection.execute(
            """SELECT provider, last_run_at, last_success_at, last_error_code,
                      accepted_count, error_count
                 FROM scheduler_provider_status ORDER BY provider"""
        ):
            last_success = text_to_datetime(row[2])
            lag = None
            if last_success is not None:
                lag = max(0.0, (now - last_success).total_seconds())
            providers[row[0]] = {
                "last_run_at": row[1],
                "last_success_at": row[2],
                "last_error_code": row[3],
                "accepted_count": row[4],
                "error_count": row[5],
                "lag_seconds": lag,
            }
        result: Dict[str, Any] = {
            "enabled": bool(config[0]) if config else False,
            "backend": config[1] if config else None,
            "interval_seconds": config[2] if config else None,
            "max_jitter_seconds": config[3] if config else None,
            "collector_version": config[4] if config else None,
            "managed_executable_version": config[5] if config else None,
            "pending_outbox_count": int(pending_outbox_count),
            "providers": providers,
        }
        if latest:
            result["last_tick"] = {
                "tick_id": latest[0],
                "started_at": latest[1],
                "finished_at": latest[2],
                "status": latest[3],
                "jitter_seconds": latest[4],
                "provider_count": latest[5],
                "accepted_count": latest[6],
                "error_count": latest[7],
                "diagnostic_codes": tuple(json.loads(latest[8])),
            }
        return result


class CollectorScheduler:
    """Run one provider-isolated tick under a kernel lock."""

    def __init__(
        self,
        state_path: str,
        runtime_factory: Callable[[], Any],
        adapters_factory: Callable[[], Iterable[Any]],
        *,
        config: Optional[SchedulerConfig] = None,
        lock_path: Optional[str] = None,
        sleep: Callable[[float], None] = time.sleep,
        rng: Optional[Any] = None,
    ) -> None:
        self.state_path = state_path
        self.runtime_factory = runtime_factory
        self.adapters_factory = adapters_factory
        self.config = config or SchedulerConfig()
        self.lock = AdvisoryLock(
            Path(lock_path) if lock_path else Path(state_path).with_suffix(".lock")
        )
        self.sleep = sleep
        self.rng = rng or random.SystemRandom()

    def run_tick(self) -> TickResult:
        if not self.config.enabled:
            return TickResult(status="disabled", error_code="scheduler_disabled")
        try:
            handle = self.lock.try_acquire()
        except LockUnavailable:
            return TickResult(status="unavailable", error_code="lock_unavailable")
        if handle is None:
            return TickResult(status="locked")
        runtime = None
        tick_id = "tick:" + uuid.uuid4().hex
        jitter = 0
        started = utc_now()
        summaries: Tuple[Any, ...] = ()
        status = "failed"
        error_code = None
        try:
            jitter = self._jitter()
            runtime = self.runtime_factory()
            state = SchedulerStateStore(runtime.connection)
            state.ensure_schema()
            state.configure(self.config)
            state.record_started(tick_id, started, jitter)
            if jitter:
                self.sleep(jitter)
            summaries = tuple(self.adapters_factory())
            summaries = tuple(runtime.collect_all(summaries))
            status = _status_for_summaries(summaries)
        except Exception:
            error_code = "scheduler_error"
            status = "failed"
        finally:
            finished = utc_now()
            try:
                if runtime is not None:
                    try:
                        try:
                            SchedulerStateStore(runtime.connection).record_finished(
                                tick_id, finished, status, summaries, error_code
                            )
                        except Exception:
                            error_code = error_code or "scheduler_error"
                            status = "failed"
                    finally:
                        try:
                            runtime.close()
                        except Exception:
                            error_code = error_code or "scheduler_error"
                            status = "failed"
            finally:
                handle.release()
        return TickResult(
            status=status,
            tick_id=tick_id,
            jitter_seconds=jitter,
            summaries=summaries,
            error_code=error_code,
        )

    def _jitter(self) -> int:
        if self.config.max_jitter_seconds == 0:
            return 0
        value = self.rng.randint(0, self.config.max_jitter_seconds)
        if not isinstance(value, int) or value < 0:
            raise ValueError("RNG returned invalid jitter")
        return min(value, self.config.max_jitter_seconds)


def load_scheduler_status(state_path: str) -> Mapping[str, Any]:
    connection = open_state_database(state_path)
    try:
        store = SchedulerStateStore(connection)
        store.ensure_schema()
        pending = connection.execute(
            "SELECT COUNT(*) FROM event_outbox WHERE state IN ('pending', 'retry')"
        ).fetchone()[0]
        return store.snapshot(int(pending))
    finally:
        connection.close()


def render_launchd_plist(
    executable: str,
    arguments: Iterable[str],
    *,
    label: str = "com.agy-token-report.collector",
    interval_seconds: int = 3600,
    stdout_path: str = "/tmp/agy-token-report-collector.log",
) -> str:
    """Render a shell-free launchd ProgramArguments plist."""

    if interval_seconds < 1 or not executable or not label:
        raise ValueError("invalid launchd specification")
    argv = (executable,) + tuple(str(argument) for argument in arguments)
    escaped = "".join(
        "    <string>%s</string>\n" % html.escape(item, quote=True)
        for item in argv
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
        '"https://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0"><dict>\n'
        "  <key>Label</key><string>%s</string>\n"
        "  <key>ProgramArguments</key><array>\n%s  </array>\n"
        "  <key>RunAtLoad</key><true/>\n"
        "  <key>StartInterval</key><integer>%d</integer>\n"
        "  <key>StandardOutPath</key><string>%s</string>\n"
        "  <key>StandardErrorPath</key><string>%s</string>\n"
        "</dict></plist>\n"
        % (
            html.escape(label, quote=True),
            escaped,
            interval_seconds,
            html.escape(stdout_path, quote=True),
            html.escape(stdout_path, quote=True),
        )
    )


def _status_for_summaries(summaries: Tuple[Any, ...]) -> str:
    if not summaries:
        return "failed"
    errors = sum(int(getattr(summary, "error_count", 0)) for summary in summaries)
    return "partial" if errors and errors < len(summaries) else ("failed" if errors else "success")
