"""Local release, configuration, and atomic-file operations for macOS install."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
from email.parser import Parser
from pathlib import Path
import plistlib
import re
import secrets
import shutil
import stat
import subprocess
import zipfile
from typing import Any, Mapping, Optional, Sequence

from .macos_install_types import (
    PLIST_FOREIGN,
    PLIST_MISSING,
    PLIST_OWNED,
    RELEASE_MANIFEST_NAME,
    SERVICE_LABEL,
    InstallerError,
    InstallPaths,
    ReleaseInfo,
    canonical_plist_path,
)


def absolute_path(path: Path) -> Path:
    """Normalize a user path without resolving symlinks."""

    return Path(os.path.abspath(os.path.expanduser(str(path))))


def assert_plist_path(paths: InstallPaths) -> None:
    candidate = absolute_path(paths.plist)
    canonical = absolute_path(canonical_plist_path())
    if candidate != canonical or candidate.name != SERVICE_LABEL + ".plist":
        raise InstallerError("launchd plist must use the canonical product path")
    if candidate.is_symlink():
        raise InstallerError("launchd plist symlink is not allowed")


def assert_existing_plist_ownership(paths: InstallPaths) -> None:
    assert_plist_path(paths)
    if paths.plist.is_symlink():
        raise InstallerError("launchd plist symlink is not allowed")
    if not paths.plist.exists():
        return
    if not paths.plist.is_file() or not plist_is_owned(paths):
        raise InstallerError("existing launchd plist is not product-owned")


def plist_state(paths: InstallPaths) -> str:
    if paths.plist.is_symlink():
        return PLIST_FOREIGN
    if not paths.plist.exists():
        return PLIST_MISSING
    if paths.plist.is_file() and plist_is_owned(paths):
        return PLIST_OWNED
    return PLIST_FOREIGN


def plist_is_owned(paths: InstallPaths) -> bool:
    try:
        with paths.plist.open("rb") as handle:
            payload = plistlib.load(handle)
    except (OSError, plistlib.InvalidFileException, ValueError, TypeError):
        return False
    if not isinstance(payload, Mapping):
        return False
    expected_arguments = [
        str(paths.current / "venv" / "bin" / "agy-collector"),
        "run-tick",
        "--config",
        str(paths.config),
    ]
    if payload.get("Label") != SERVICE_LABEL:
        return False
    if payload.get("ProgramArguments") != expected_arguments:
        return False
    if payload.get("StandardOutPath") != str(paths.log):
        return False
    if payload.get("StandardErrorPath") != str(paths.log):
        return False
    marker = payload.get("AGYTokenReportInstallRoot")
    if marker is not None and marker != str(paths.root):
        return False
    interval = payload.get("StartInterval")
    return (
        payload.get("RunAtLoad") is True
        and isinstance(interval, int)
        and not isinstance(interval, bool)
        and interval > 0
    )


def plist_payload(paths: InstallPaths, interval_seconds: int) -> Mapping[str, Any]:
    return {
        "Label": SERVICE_LABEL,
        "ProgramArguments": [
            str(paths.current / "venv" / "bin" / "agy-collector"),
            "run-tick",
            "--config",
            str(paths.config),
        ],
        "RunAtLoad": True,
        "StartInterval": interval_seconds,
        "StandardOutPath": str(paths.log),
        "StandardErrorPath": str(paths.log),
    }


def launchctl_output_matches(paths: InstallPaths, output: str) -> bool:
    expected_executable = str(paths.current / "venv" / "bin" / "agy-collector")
    fields = {}
    for line in output.splitlines():
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        fields[key.strip()] = value.strip()
    return (
        fields.get("path") == str(paths.plist)
        and fields.get("program") == expected_executable
    )


def prepare_release(
    paths: InstallPaths,
    wheel_path: Path,
    python_executable: str,
) -> ReleaseInfo:
    wheel_path = wheel_path.expanduser().resolve()
    if not wheel_path.is_file() or wheel_path.suffix != ".whl":
        raise InstallerError("--wheel must point to a wheel file")
    version = wheel_version(wheel_path)
    wheel_sha256 = sha256(wheel_path)
    safe_version = re.sub(r"[^A-Za-z0-9._-]", "_", version)
    release_name = safe_version + "-" + wheel_sha256[:16]
    release_directory = paths.releases / release_name
    if release_directory.exists():
        existing = release_from_directory(paths, release_name)
        if existing.wheel_sha256 != wheel_sha256:
            raise InstallerError("release directory has a different wheel digest")
        validate_release_executables(existing)
        return existing

    release_directory.mkdir(mode=0o700)
    try:
        venv_directory = release_directory / "venv"
        run_checked([python_executable, "-m", "venv", str(venv_directory)])
        venv_python = venv_directory / "bin" / "python"
        run_checked(
            [
                str(venv_python),
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                "--no-input",
                str(wheel_path),
            ]
        )
        release = ReleaseInfo(
            name=release_name,
            version=version,
            wheel_sha256=wheel_sha256,
            directory=release_directory,
        )
        write_release_manifest(release_directory, release)
        validate_release_executables(
            ReleaseInfo(
                name=release_name,
                version=version,
                wheel_sha256=wheel_sha256,
                directory=release_directory,
            )
        )
        return release
    except Exception:
        if release_directory.exists() or release_directory.is_symlink():
            if release_directory.is_symlink():
                release_directory.unlink()
            else:
                shutil.rmtree(release_directory)
        raise


def release_from_directory(paths: InstallPaths, name: str) -> ReleaseInfo:
    if not safe_release_name(name):
        raise InstallerError("release name is invalid")
    directory = paths.releases / name
    assert_child_directory(paths.releases, directory)
    if not directory.is_dir() or directory.is_symlink():
        raise InstallerError("release directory is missing")
    data = read_json(directory / RELEASE_MANIFEST_NAME)
    version = data.get("version")
    wheel_sha256 = data.get("wheel_sha256")
    if not isinstance(version, str) or not isinstance(wheel_sha256, str):
        raise InstallerError("release manifest is invalid")
    release = ReleaseInfo(name, version, wheel_sha256, directory)
    validate_release_executables(release)
    return release


def validate_release_executables(release: ReleaseInfo) -> None:
    if not release.executable.is_file() or not os.access(release.executable, os.X_OK):
        raise InstallerError("release collector executable is missing")
    python_path = release.directory / "venv" / "bin" / "python"
    if not python_path.is_file():
        raise InstallerError("release Python executable is missing")
    version_result = run_capture(
        [
            str(python_path),
            "-c",
            "from importlib.metadata import version; print(version('agy-token-report'))",
        ]
    )
    if version_result.strip() != release.version:
        raise InstallerError("installed package version does not match release")
    for command in (
        "agy-token-report",
        "agy-tokens",
        "agy-collector",
        "agy-macos-install",
    ):
        run_checked([str(release.directory / "venv" / "bin" / command), "--version"])


def ensure_runtime_files(paths: InstallPaths, *, fresh: bool) -> None:
    ensure_private_dir(paths.config_dir)
    ensure_private_dir(paths.state_dir)
    ensure_private_dir(paths.log_dir)
    if paths.secret.exists() and paths.secret.is_symlink():
        raise InstallerError("install secret symlink is not allowed")
    if not paths.secret.exists():
        if not fresh:
            raise InstallerError("existing install secret is missing")
        atomic_write_bytes(paths.secret, secrets.token_bytes(32))
    elif not paths.secret.is_file():
        raise InstallerError("install secret path is not a regular file")
    if paths.config.exists() and paths.config.is_symlink():
        raise InstallerError("collector config symlink is not allowed")
    if not paths.config.exists():
        device_key = "device:" + secrets.token_hex(16)
        atomic_write_json(
            paths.config,
            {
                "enabled": False,
                "backend": "launchd",
                "interval_seconds": 3600,
                "max_jitter_seconds": 300,
                "collector_version": "collector-runtime-v1",
                "device_key": device_key,
                "state_path": str(paths.state),
                "install_secret_file": str(paths.secret),
                "providers": {},
            },
        )
    elif not paths.config.is_file():
        raise InstallerError("collector config path is not a regular file")


def install_manifest(release: ReleaseInfo, previous: Optional[str]) -> Mapping[str, Any]:
    return {
        "schema_version": 1,
        "service_label": SERVICE_LABEL,
        "current_release": release.name,
        "previous_release": previous,
        "version": release.version,
        "wheel_sha256": release.wheel_sha256,
        "installed_at": now(),
    }


def write_release_manifest(directory: Path, release: ReleaseInfo) -> None:
    atomic_write_json(
        directory / RELEASE_MANIFEST_NAME,
        {
            "schema_version": 1,
            "name": release.name,
            "version": release.version,
            "wheel_sha256": release.wheel_sha256,
        },
    )


def read_json(path: Path) -> Mapping[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError) as exc:
        raise InstallerError("invalid JSON state file") from exc
    if not isinstance(data, Mapping):
        raise InstallerError("JSON state file must contain an object")
    return data


def atomic_write_json(path: Path, value: Mapping[str, Any]) -> None:
    atomic_write_bytes(
        path,
        (
            json.dumps(value, ensure_ascii=True, sort_keys=True, indent=2) + "\n"
        ).encode("utf-8"),
    )


def atomic_write_bytes(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.parent / ("." + path.name + "." + secrets.token_hex(8))
    descriptor = os.open(
        str(temporary), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
    )
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists() or temporary.is_symlink():
            temporary.unlink()


def restore_file(path: Path, content: Optional[bytes]) -> None:
    if content is None:
        remove_file(path)
    else:
        atomic_write_bytes(path, content)


def remove_file(path: Path) -> None:
    if path.exists() or path.is_symlink():
        path.unlink()


def ensure_private_dir(path: Path) -> None:
    if path.exists() and path.is_symlink():
        raise InstallerError("private directory symlink is not allowed")
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & 0o077:
        raise InstallerError("private directory permissions are too broad")


def assert_child_directory(parent: Path, child: Path) -> None:
    parent_resolved = parent.resolve()
    child_resolved = child.resolve()
    if child_resolved.parent != parent_resolved:
        raise InstallerError("path escapes managed directory")


def assert_safe_purge_root(root: Path) -> None:
    if (
        root.is_symlink()
        or root == Path("/")
        or root == root.parent
        or not root.name.startswith("agy-token-report")
    ):
        raise InstallerError("refusing to purge an unsafe install root")


def safe_release_name(value: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", value))


def wheel_version(path: Path) -> str:
    try:
        with zipfile.ZipFile(path) as archive:
            metadata_names = [
                name for name in archive.namelist() if name.endswith(".dist-info/METADATA")
            ]
            if len(metadata_names) != 1:
                raise InstallerError("wheel metadata is invalid")
            metadata = Parser().parsestr(
                archive.read(metadata_names[0]).decode("utf-8", "strict")
            )
    except (OSError, ValueError, UnicodeError, zipfile.BadZipFile) as exc:
        raise InstallerError("wheel cannot be read") from exc
    value = metadata.get("Version")
    if not value or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.!+_-]{0,63}", value):
        raise InstallerError("wheel version is invalid")
    return value


def run_checked(command: Sequence[str]) -> None:
    result = run_process(command)
    if result.returncode != 0:
        raise InstallerError("installer command failed: " + command[0])


def run_capture(command: Sequence[str]) -> str:
    result = run_process(command)
    if result.returncode != 0:
        raise InstallerError("installer command failed: " + command[0])
    return result.stdout


def run_process(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            list(command),
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
    except OSError as exc:
        raise InstallerError("required installer command is unavailable") from exc


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z"
    )
