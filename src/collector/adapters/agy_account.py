"""Local-only Antigravity account timeline resolution."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional, Tuple


_AUTH_PATTERNS = (
    re.compile(r"authenticated successfully as\s+([\w.+'-]+@[\w.-]+)"),
    re.compile(r"applyAuthResult:\s*email=([\w.+'-]+@[\w.-]+)"),
)
_TIME_PATTERN = re.compile(r"[IWEF](\d{4})\s+(\d{2}:\d{2}:\d{2}\.\d+)")


@dataclass(frozen=True)
class AccountResolution:
    """Raw local account hint that must be HMAC-projected before persistence."""

    identity: Optional[str]
    quality: str


@dataclass(frozen=True)
class AgyAccountTimeline:
    """Chronological account observations extracted without retaining log lines."""

    events: Tuple[Tuple[datetime, str], ...] = ()
    current_identity: Optional[str] = None
    current_observed_at: Optional[datetime] = None

    @classmethod
    def from_root(cls, gemini_root: Path) -> "AgyAccountTimeline":
        current, observed_at = _read_current_account(gemini_root)
        events = _read_auth_events(gemini_root / "antigravity-cli" / "log")
        return cls(
            events=tuple(events),
            current_identity=current,
            current_observed_at=observed_at,
        )

    def resolve(self, event_time: Optional[datetime]) -> AccountResolution:
        if event_time is None:
            return AccountResolution(None, "unknown")
        event_time = _as_utc(event_time)
        match = None
        for observed_at, identity in self.events:
            if observed_at > event_time:
                break
            match = identity
        if match is not None:
            return AccountResolution(match, "auth_log")
        if self.current_identity and self.current_observed_at:
            if self.current_observed_at <= event_time:
                return AccountResolution(self.current_identity, "current_config")
        return AccountResolution(None, "unknown")


def _read_current_account(root: Path) -> Tuple[Optional[str], Optional[datetime]]:
    path = root / "google_accounts.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        active = data.get("active")
        if not isinstance(active, str) or not active:
            return None, None
        observed_at = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
        return active, observed_at
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None, None


def _read_auth_events(log_root: Path) -> List[Tuple[datetime, str]]:
    observations = []
    try:
        paths = sorted(log_root.glob("*.log"))
    except OSError:
        return observations
    for path in paths:
        observations.extend(_read_log(path))
    observations.sort(key=lambda item: item[0])
    deduplicated = []
    for item in observations:
        if not deduplicated or deduplicated[-1][1] != item[1]:
            deduplicated.append(item)
    return deduplicated


def _read_log(path: Path) -> List[Tuple[datetime, str]]:
    observations = []
    try:
        reference = datetime.fromtimestamp(path.stat().st_mtime).astimezone()
        with path.open("r", encoding="utf-8", errors="ignore") as handle:
            for line in handle:
                identity = _extract_identity(line)
                if identity is None:
                    continue
                observed_at = _extract_time(line, reference)
                if observed_at is not None:
                    observations.append((observed_at, identity))
    except OSError:
        return observations
    return observations


def _extract_identity(line: str) -> Optional[str]:
    for pattern in _AUTH_PATTERNS:
        match = pattern.search(line)
        if match:
            return match.group(1)
    return None


def _extract_time(line: str, reference: datetime) -> Optional[datetime]:
    match = _TIME_PATTERN.search(line)
    if not match:
        return None
    month_day, clock = match.groups()
    value = "%04d-%s-%s" % (reference.year, month_day, clock)
    try:
        local = datetime.strptime(value, "%Y-%m%d-%H:%M:%S.%f").astimezone()
    except ValueError:
        return None
    if local > reference + timedelta(days=2):
        local = local.replace(year=local.year - 1)
    return local.astimezone(timezone.utc)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.astimezone().astimezone(timezone.utc)
    return value.astimezone(timezone.utc)
