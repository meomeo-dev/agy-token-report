"""Shared types and paths for the macOS installer."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


SERVICE_LABEL = "com.agy-token-report.collector"
DEFAULT_ROOT = Path("~/Library/Application Support/agy-token-report")
DEFAULT_PLIST = Path("~/Library/LaunchAgents/") / (SERVICE_LABEL + ".plist")
SERVICE_NOT_LOADED = "not_loaded"
SERVICE_OWNED = "owned"
SERVICE_FOREIGN = "foreign"
PLIST_MISSING = "missing"
PLIST_OWNED = "owned"
PLIST_FOREIGN = "foreign"
MANIFEST_NAME = "install.json"
RELEASE_MANIFEST_NAME = "release.json"
CONFIG_NAME = "collector.json"
SECRET_NAME = "install-secret"
STATE_NAME = "collector.sqlite3"
LOG_NAME = "collector.log"


class InstallerError(RuntimeError):
    """An installation operation could not be completed safely."""


@dataclass(frozen=True)
class InstallPaths:
    root: Path
    plist: Path

    @property
    def releases(self) -> Path:
        return self.root / "releases"

    @property
    def current(self) -> Path:
        return self.root / "current"

    @property
    def manifest(self) -> Path:
        return self.root / MANIFEST_NAME

    @property
    def config_dir(self) -> Path:
        return self.root / "config"

    @property
    def config(self) -> Path:
        return self.config_dir / CONFIG_NAME

    @property
    def secret(self) -> Path:
        return self.config_dir / SECRET_NAME

    @property
    def state_dir(self) -> Path:
        return self.root / "state"

    @property
    def state(self) -> Path:
        return self.state_dir / STATE_NAME

    @property
    def log_dir(self) -> Path:
        return self.root / "log"

    @property
    def log(self) -> Path:
        return self.log_dir / LOG_NAME


def canonical_plist_path() -> Path:
    """Return the only plist path managed by the product installer."""

    return Path.home() / "Library" / "LaunchAgents" / (SERVICE_LABEL + ".plist")


@dataclass(frozen=True)
class ReleaseInfo:
    name: str
    version: str
    wheel_sha256: str
    directory: Path

    @property
    def executable(self) -> Path:
        return self.directory / "venv" / "bin" / "agy-collector"
