"""Production macOS user-level installer for the collector runtime."""

from __future__ import annotations

import argparse
import json
import os
from importlib.metadata import PackageNotFoundError, version as package_version
from pathlib import Path
import plistlib
import subprocess
import sys
from typing import Any, Mapping, Optional, Sequence

from .macos_install_ops import (
    assert_child_directory,
    assert_safe_purge_root,
    assert_existing_plist_ownership as _assert_existing_plist_ownership,
    assert_plist_path as _assert_plist_path,
    atomic_write_bytes,
    atomic_write_json,
    absolute_path as _absolute_path,
    ensure_private_dir,
    ensure_runtime_files,
    install_manifest,
    launchctl_output_matches as _launchctl_output_matches,
    plist_is_owned as _plist_is_owned,  # noqa: F401 (compatibility helper)
    plist_payload as _plist_payload,
    plist_state as _plist_state,
    prepare_release,
    read_json,
    release_from_directory,
    remove_file,
    restore_file,
)
from .macos_install_types import (
    DEFAULT_PLIST,
    DEFAULT_ROOT,
    PLIST_FOREIGN,
    PLIST_OWNED,
    SERVICE_LABEL,
    SERVICE_FOREIGN,
    SERVICE_NOT_LOADED,
    SERVICE_OWNED,
    InstallerError,
    InstallPaths,
    ReleaseInfo,
)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        _require_macos()
        paths = InstallPaths(
            root=_absolute_path(args.root),
            plist=_absolute_path(args.plist),
        )
        result = _dispatch(paths, args)
        if result is not None:
            print(json.dumps(result, ensure_ascii=True, sort_keys=True))
        return 0
    except (InstallerError, OSError, ValueError, subprocess.SubprocessError) as exc:
        print("installer_error: " + str(exc), file=sys.stderr)
        return 2


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agy-macos-install")
    parser.add_argument(
        "--version",
        action="version",
        version="%(prog)s " + _installed_version(),
    )
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--plist", type=Path, default=DEFAULT_PLIST)
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--interval-seconds", type=int, default=3600)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("install", "upgrade"):
        command = commands.add_parser(name)
        command.add_argument("--wheel", type=Path, required=True)
    for name in ("start", "stop", "status", "rollback"):
        commands.add_parser(name)
    uninstall = commands.add_parser("uninstall")
    uninstall.add_argument("--purge", action="store_true")
    uninstall.add_argument("--confirm-root")
    return parser


def _dispatch(paths: InstallPaths, args: argparse.Namespace) -> Optional[Mapping[str, Any]]:
    if args.interval_seconds < 1:
        raise InstallerError("interval-seconds must be positive")
    if args.command == "install":
        _install(paths, args.wheel, args.python, args.interval_seconds)
    elif args.command == "upgrade":
        _upgrade(paths, args.wheel, args.python, args.interval_seconds)
    elif args.command == "start":
        _start_service(paths)
    elif args.command == "stop":
        _stop_service(paths)
    elif args.command == "rollback":
        _rollback(paths, args.interval_seconds)
    elif args.command == "uninstall":
        _uninstall(paths, args.purge, args.confirm_root)
    elif args.command != "status":
        raise InstallerError("unsupported installer command")
    return _status(paths)


def _install(
    paths: InstallPaths,
    wheel: Path,
    python_executable: str,
    interval_seconds: int,
) -> None:
    _assert_plist_path(paths)
    _assert_existing_plist_ownership(paths)
    _assert_install_root(paths.root)
    if paths.manifest.exists() or paths.current.exists():
        raise InstallerError("an installation already exists; use upgrade")
    ensure_private_dir(paths.root)
    ensure_private_dir(paths.releases)
    ensure_runtime_files(paths, fresh=True)
    release = prepare_release(paths, wheel, python_executable)
    _activate(paths, release, previous=None, interval_seconds=interval_seconds)


def _upgrade(
    paths: InstallPaths,
    wheel: Path,
    python_executable: str,
    interval_seconds: int,
) -> None:
    _assert_plist_path(paths)
    _assert_existing_plist_ownership(paths)
    _assert_install_root(paths.root)
    manifest = _load_manifest(paths)
    if manifest is None or not paths.current.is_symlink():
        raise InstallerError("no existing installation to upgrade")
    ensure_private_dir(paths.root)
    ensure_private_dir(paths.releases)
    ensure_runtime_files(paths, fresh=False)
    release = prepare_release(paths, wheel, python_executable)
    current_name = _current_release_name(manifest)
    if release.name == current_name:
        raise InstallerError("the requested release is already active")
    _activate(
        paths,
        release,
        previous=current_name,
        interval_seconds=interval_seconds,
    )


def _rollback(paths: InstallPaths, interval_seconds: int) -> None:
    _assert_plist_path(paths)
    _assert_existing_plist_ownership(paths)
    _assert_install_root(paths.root)
    manifest = _load_manifest(paths)
    if manifest is None:
        raise InstallerError("no installation manifest exists")
    current_name = _current_release_name(manifest)
    previous_name = manifest.get("previous_release")
    if not isinstance(previous_name, str) or not previous_name:
        raise InstallerError("no previous release is available")
    if previous_name == current_name:
        raise InstallerError("previous release is the current release")
    release = release_from_directory(paths, previous_name)
    _activate(
        paths,
        release,
        previous=current_name,
        interval_seconds=interval_seconds,
    )


def _uninstall(
    paths: InstallPaths,
    purge: bool,
    confirmation: Optional[str],
) -> None:
    _assert_plist_path(paths)
    _assert_existing_plist_ownership(paths)
    _assert_install_root(paths.root)
    if purge:
        if confirmation is None:
            raise InstallerError("--purge requires --confirm-root")
        if _absolute_path(Path(confirmation)) != paths.root:
            raise InstallerError("--confirm-root does not match the install root")
        _stop_service(paths)
        _remove_plist(paths)
        if paths.root.exists():
            assert_safe_purge_root(paths.root)
            if paths.root.is_symlink():
                paths.root.unlink()
            else:
                _purge_root(paths.root)
        return
    _stop_service(paths)
    _remove_plist(paths)
    _remove_current(paths)
    if paths.releases.exists():
        assert_child_directory(paths.root, paths.releases)
        _purge_root(paths.releases)
    remove_file(paths.manifest)


def _activate(
    paths: InstallPaths,
    release: ReleaseInfo,
    *,
    previous: Optional[str],
    interval_seconds: int,
) -> None:
    _assert_plist_path(paths)
    _assert_existing_plist_ownership(paths)
    _assert_service_ownership(paths)
    old_target = _current_target(paths)
    old_manifest = paths.manifest.read_bytes() if paths.manifest.exists() else None
    old_plist = paths.plist.read_bytes() if paths.plist.exists() else None
    was_loaded = _service_state(paths) == SERVICE_OWNED
    if was_loaded:
        _stop_service(paths)
    try:
        _switch_current(paths, release.name)
        atomic_write_json(paths.manifest, install_manifest(release, previous))
        _write_plist(paths, interval_seconds)
        _start_service(paths)
    except Exception as exc:
        try:
            _stop_service(paths)
        except Exception:
            pass
        try:
            if old_target is None:
                _remove_current(paths)
            else:
                _switch_current(paths, old_target)
            restore_file(paths.manifest, old_manifest)
            restore_file(paths.plist, old_plist)
            if was_loaded and old_target is not None:
                _start_service(paths)
        except Exception as restore_exc:
            raise InstallerError("activation failed and restore failed") from restore_exc
        raise InstallerError("activation failed; previous release restored") from exc


def _write_plist(paths: InstallPaths, interval_seconds: int) -> None:
    _assert_plist_path(paths)
    _assert_existing_plist_ownership(paths)
    paths.plist.parent.mkdir(parents=True, exist_ok=True)
    payload = _plist_payload(paths, interval_seconds)
    atomic_write_bytes(
        paths.plist,
        plistlib.dumps(payload, fmt=plistlib.FMT_XML, sort_keys=False),
    )


def _start_service(paths: InstallPaths) -> None:
    _assert_plist_path(paths)
    if not paths.plist.is_file():
        raise InstallerError("launchd plist is missing")
    _assert_existing_plist_ownership(paths)
    state = _assert_service_ownership(paths)
    if state == SERVICE_OWNED:
        _run_launchctl(["kickstart", "-k", _service_target()])
    else:
        _run_launchctl(["bootstrap", _service_domain(), str(paths.plist)])


def _stop_service(paths: Optional[InstallPaths] = None) -> None:
    if paths is not None:
        _assert_plist_path(paths)
        state = _assert_service_ownership(paths)
    else:
        state = SERVICE_OWNED if _service_loaded() else SERVICE_NOT_LOADED
    if state == SERVICE_NOT_LOADED:
        return
    _run_launchctl(["bootout", _service_target()])
    if paths is not None:
        stopped_state = _service_state(paths)
    else:
        stopped_state = SERVICE_OWNED if _service_loaded() else SERVICE_NOT_LOADED
    if stopped_state != SERVICE_NOT_LOADED:
        raise InstallerError("launchd service did not stop")


def _service_loaded() -> bool:
    return _service_print().returncode == 0


def _service_state(paths: InstallPaths) -> str:
    result = _service_print()
    if result.returncode != 0:
        return SERVICE_NOT_LOADED
    if _launchctl_output_matches(paths, result.stdout):
        return SERVICE_OWNED
    return SERVICE_FOREIGN


def _service_print() -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["launchctl", "print", _service_target()],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _run_launchctl(arguments: Sequence[str]) -> None:
    try:
        result = subprocess.run(
            ["launchctl", *arguments],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError as exc:
        raise InstallerError("launchctl is unavailable") from exc
    if result.returncode != 0:
        raise InstallerError("launchctl command failed: " + arguments[0])


def _assert_service_ownership(paths: InstallPaths) -> str:
    state = _service_state(paths)
    if state == SERVICE_NOT_LOADED:
        return state
    if state == SERVICE_OWNED:
        return state
    raise InstallerError("loaded collector service belongs to another install root")


def _status(paths: InstallPaths) -> Mapping[str, Any]:
    _assert_plist_path(paths)
    _assert_install_root(paths.root)
    manifest = _load_manifest(paths)
    service_state = _service_state(paths)
    plist_state = _plist_state(paths)
    result: dict[str, Any] = {
        "installed": manifest is not None and paths.current.is_symlink(),
        "plist_present": plist_state in (PLIST_OWNED, PLIST_FOREIGN),
        "plist_owned": plist_state == PLIST_OWNED,
        "plist_state": plist_state,
        "service_state": service_state,
        "service_loaded": service_state == SERVICE_OWNED,
        "service_owned": service_state == SERVICE_OWNED,
        "config_preserved": paths.config.is_file(),
        "state_preserved": paths.state.exists(),
    }
    if manifest is not None:
        result.update(
            {
                "current_release": manifest.get("current_release"),
                "previous_release": manifest.get("previous_release"),
                "version": manifest.get("version"),
            }
        )
    return result


def _load_manifest(paths: InstallPaths) -> Optional[Mapping[str, Any]]:
    if not paths.manifest.exists():
        return None
    data = read_json(paths.manifest)
    if data.get("schema_version") != 1 or data.get("service_label") != SERVICE_LABEL:
        raise InstallerError("install manifest is invalid")
    _current_release_name(data)
    return data


def _current_release_name(manifest: Mapping[str, Any]) -> str:
    value = manifest.get("current_release")
    if not isinstance(value, str):
        raise InstallerError("install manifest release is invalid")
    return value


def _switch_current(paths: InstallPaths, release_name: str) -> None:
    release = paths.releases / release_name
    assert_child_directory(paths.releases, release)
    if not release.is_dir() or release.is_symlink():
        raise InstallerError("cannot activate missing release")
    if paths.current.exists() and not paths.current.is_symlink():
        raise InstallerError("current path is not a symlink")
    temporary = paths.root / (".current-" + os.urandom(8).hex())
    temporary.symlink_to(Path("releases") / release_name)
    try:
        os.replace(temporary, paths.current)
    finally:
        if temporary.exists() or temporary.is_symlink():
            temporary.unlink()


def _current_target(paths: InstallPaths) -> Optional[str]:
    if not paths.current.exists() and not paths.current.is_symlink():
        return None
    if not paths.current.is_symlink():
        raise InstallerError("current path is not a symlink")
    target = paths.current.resolve()
    assert_child_directory(paths.releases, target)
    return target.name


def _remove_current(paths: InstallPaths) -> None:
    if paths.current.exists() or paths.current.is_symlink():
        if not paths.current.is_symlink():
            raise InstallerError("current path is not a symlink")
        paths.current.unlink()


def _remove_plist(paths: InstallPaths) -> None:
    _assert_plist_path(paths)
    if paths.plist.exists() or paths.plist.is_symlink():
        if paths.plist.is_symlink():
            raise InstallerError("launchd plist symlink is not allowed")
        _assert_existing_plist_ownership(paths)
        paths.plist.unlink()


def _purge_root(path: Path) -> None:
    if path.is_symlink():
        raise InstallerError("refusing to purge symlink")
    for child in path.iterdir():
        if child.is_symlink() or child.is_file():
            child.unlink()
        elif child.is_dir():
            _purge_root(child)
    path.rmdir()


def _assert_install_root(root: Path) -> None:
    if root.exists() and root.is_symlink():
        raise InstallerError("install root symlink is not allowed")
    if root.parent == root or root == Path("/"):
        raise InstallerError("unsafe install root")


def _service_domain() -> str:
    return "gui/" + str(os.getuid())


def _service_target() -> str:
    return _service_domain() + "/" + SERVICE_LABEL


def _require_macos() -> None:
    if sys.platform != "darwin":
        raise InstallerError("macOS launchd installer requires Darwin")


def _installed_version() -> str:
    try:
        return package_version("agy-token-report")
    except PackageNotFoundError:
        return "0+unknown"


if __name__ == "__main__":
    raise SystemExit(main())
