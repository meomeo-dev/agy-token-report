"""Non-interactive command entry point for scheduled collector ticks."""

from __future__ import annotations

import argparse
import json
import os
import platform
import sqlite3
import stat
import subprocess
import sys
from importlib.metadata import PackageNotFoundError, version as package_version
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from src.models.privacy.claude import default_profile as claude_profile
from src.models.privacy.codex import default_profile as codex_profile
from src.models.privacy.opencode import default_profile as opencode_profile
from src.models.privacy.pi import default_profile as pi_profile
from src.models.privacy.agy import default_profile as agy_profile

from .adapters import (
    AgyAdapter,
    AgyAdapterConfig,
    ClaudeAdapter,
    ClaudeAdapterConfig,
    CodexAdapter,
    CodexAdapterConfig,
    OpenCodeAdapter,
    OpenCodeAdapterConfig,
    PiAdapter,
    PiAdapterConfig,
)
from .account_identity import resolver_for_tool
from .batch import BatchBuilder
from .cursor import open_state_database
from .key_management import RecipientKey
from .key_lifecycle import (
    DEFAULT_ANALYSIS_MANIFEST,
    KEYCHAIN_SERVICE,
    KeyLifecycleManager,
)
from .runtime import CollectorRuntime
from .scheduler import (
    CollectorScheduler,
    SchedulerConfig,
    load_scheduler_status,
    render_launchd_plist,
)
from .transport import BatchFlushRunner
from .transport_github import GitHubTransport, GitHubTransportConfig, UrllibGitHubApi


MAX_CONFIG_BYTES = 128 * 1024
PROVIDERS = ("agy", "claude", "codex", "opencode", "pi")


def _installed_version() -> str:
    try:
        return package_version("agy-token-report")
    except PackageNotFoundError:
        return "0+unknown"


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        if args.command == "key":
            print(json.dumps(_key_command(args), sort_keys=True))
            return 0
        if args.command == "status":
            print(json.dumps(load_scheduler_status(args.state_path), sort_keys=True))
            return 0
        if args.command == "render-launchd":
            print(
                render_launchd_plist(
                    args.executable,
                    ("run-tick", "--config", args.config),
                    interval_seconds=args.interval_seconds,
                    stdout_path=args.control_log_path,
                )
            )
            return 0
        if args.command == "flush":
            summary = _flush(args.config)
            print(
                json.dumps(
                    {
                        "attempted_batches": summary.attempted_batches,
                        "sent_batches": summary.sent_batches,
                        "retry_batches": summary.retry_batches,
                        "conflict_batches": summary.conflict_batches,
                        "dead_letter_batches": summary.dead_letter_batches,
                        "sent_events": summary.sent_events,
                        "error_codes": summary.error_codes,
                    },
                    sort_keys=True,
                )
            )
            return 0 if not summary.error_codes or summary.sent_batches else 1
        if args.command == "run-tick":
            result = _run_tick(args.config)
            if result.status in ("success", "partial", "locked", "disabled"):
                return 0
            return 1
    except (
        OSError,
        ValueError,
        TypeError,
        RuntimeError,
        sqlite3.Error,
        json.JSONDecodeError,
        KeyError,
    ):
        print("collector_error", file=sys.stderr)
        return 2
    return 2


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agy-collector")
    parser.add_argument(
        "--version",
        action="version",
        version="%(prog)s " + _installed_version(),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    status = subparsers.add_parser("status")
    status.add_argument("--state-path", required=True)
    render = subparsers.add_parser("render-launchd")
    render.add_argument("--executable", required=True)
    render.add_argument("--config", required=True)
    render.add_argument("--interval-seconds", type=int, default=3600)
    render.add_argument("--control-log-path", default="/tmp/agy-collector.log")
    run = subparsers.add_parser("run-tick")
    run.add_argument("--config", required=True)
    flush = subparsers.add_parser("flush")
    flush.add_argument("--config", required=True)
    key = subparsers.add_parser("key")
    key_subparsers = key.add_subparsers(dest="key_command", required=True)
    for name in ("generate", "rotate", "revoke"):
        command = key_subparsers.add_parser(name)
        command.add_argument("--key-id", required=True)
        _add_key_backend_arguments(command)
    recipient = key_subparsers.add_parser("recipient")
    recipient.add_argument("--key-id")
    _add_key_backend_arguments(recipient)
    key_status = key_subparsers.add_parser("status")
    _add_key_backend_arguments(key_status)
    return parser


def _add_key_backend_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--manifest", type=Path, default=DEFAULT_ANALYSIS_MANIFEST)
    parser.add_argument("--service", default=KEYCHAIN_SERVICE)
    parser.add_argument("--keychain", type=Path)


def _key_command(args: argparse.Namespace) -> Mapping[str, Any]:
    manager = KeyLifecycleManager(
        args.manifest,
        service=args.service,
        keychain_path=args.keychain,
    )
    try:
        if args.key_command == "generate":
            record = manager.generate(args.key_id)
            return _public_key_record(record)
        if args.key_command == "rotate":
            record = manager.rotate(args.key_id)
            return _public_key_record(record)
        if args.key_command == "revoke":
            record = manager.revoke(args.key_id)
            return _public_key_record(record)
        if args.key_command == "recipient":
            return _public_key_record(manager.recipient(args.key_id))
        if args.key_command == "status":
            return manager.status()
        raise ValueError("unsupported key command")
    finally:
        manager.close()


def _public_key_record(record: Any) -> Mapping[str, Any]:
    return dict(record.public_mapping())


def _run_tick(config_path: str):
    config = _read_config(Path(config_path))
    state_path = str(Path(_required_string(config, "state_path")).expanduser())
    install_secret = _read_secret(Path(config["install_secret_file"]))
    account_secret_path = config.get("account_secret_file")
    account_secret = (
        _read_secret(Path(account_secret_path)) if account_secret_path else None
    )
    device_key = _required_string(config, "device_key")
    scheduler_config = SchedulerConfig(
        backend=_backend(config.get("backend")),
        interval_seconds=_bounded_int(config, "interval_seconds", 3600, minimum=1),
        max_jitter_seconds=_bounded_int(config, "max_jitter_seconds", 300, minimum=0),
        collector_version=_optional_string(
            config, "collector_version", "collector-runtime-v1"
        ),
        managed_executable_version=_optional_string(
            config, "managed_executable_version", None
        ),
        enabled=_strict_bool(config, "enabled", True),
    )

    def runtime_factory():
        return CollectorRuntime(
            state_path,
            device_key=device_key,
            install_secret=install_secret,
            account_secret=account_secret,
            privacy_profiles={
                "agy": agy_profile(),
                "claude": claude_profile(),
                "codex": codex_profile(),
                "opencode": opencode_profile(),
                "pi": pi_profile(),
            },
        )

    def adapters_factory():
        return _adapters(config, device_key, install_secret)

    return CollectorScheduler(
        state_path,
        runtime_factory,
        adapters_factory,
        config=scheduler_config,
        lock_path=config.get("lock_path"),
    ).run_tick()


def _flush(config_path: str):
    config = _read_flush_config(Path(config_path))
    state_path = str(Path(_required_string(config, "state_path")).expanduser())
    batch_secret = _read_secret(Path(config["batch_secret_file"]))
    branch_secret = _read_secret(Path(config.get("branch_secret_file", config["batch_secret_file"])))
    recipient_value = _required_string(config, "recipient")
    recipient = RecipientKey.parse(recipient_value)
    repository = _required_string(config, "repository")
    token_file = Path(_required_string(config, "github_token_file"))
    api = UrllibGitHubApi(lambda: _read_secret(token_file).decode("utf-8"))
    transport = GitHubTransport(
        api,
        GitHubTransportConfig(
            repository=repository,
            data_repository=config.get("data_repository") is True,
            code_repository=config.get("code_repository"),
            expected_repository=config.get("expected_repository"),
        ),
        device_key=_required_string(config, "device_key"),
        branch_secret=branch_secret,
    )
    connection = open_state_database(state_path)
    try:
        runner = BatchFlushRunner(
            connection,
            transport,
            BatchBuilder(batch_secret, collector_version=str(config.get("collector_version", "collector-runtime-v1"))),
            recipient,
            device_branch=transport.device_branch,
            lock_path=config.get("lock_path"),
        )
        return runner.flush()
    finally:
        connection.close()


def _adapters(config: Mapping[str, Any], device_key: str, install_secret: bytes):
    providers = config.get("providers")
    if not isinstance(providers, Mapping):
        raise ValueError("providers configuration is required")
    result = []
    for name in PROVIDERS:
        item = providers.get(name)
        if item is None:
            continue
        if not isinstance(item, Mapping):
            raise ValueError("provider configuration is invalid")
        root = Path(_required_string(item, "root")).expanduser()
        account_resolver = _configured_account_resolver(name, item)
        if name == "agy":
            gemini_root = item.get("gemini_root")
            result.append(
                AgyAdapter(
                    AgyAdapterConfig(
                        database_root=root,
                        device_key=device_key,
                        install_secret=install_secret,
                        gemini_root=(
                            Path(gemini_root).expanduser()
                            if isinstance(gemini_root, str) and gemini_root
                        else None
                        ),
                    )
                )
            )
        elif name == "claude":
            result.append(
                ClaudeAdapter(
                    ClaudeAdapterConfig(
                        root,
                        device_key,
                        install_secret,
                        account_resolver=account_resolver,
                    )
                )
            )
        elif name == "codex":
            result.append(
                CodexAdapter(
                    CodexAdapterConfig(
                        root,
                        device_key,
                        install_secret,
                        account_resolver=account_resolver,
                    )
                )
            )
        elif name == "opencode":
            result.append(
                OpenCodeAdapter(
                    OpenCodeAdapterConfig(
                        root,
                        device_key,
                        install_secret,
                        account_resolver=account_resolver,
                    )
                )
            )
        else:
            result.append(
                PiAdapter(
                    PiAdapterConfig(
                        root,
                        device_key,
                        install_secret,
                        account_resolver=account_resolver,
                    )
                )
            )
    return tuple(result)


def _configured_account_resolver(
    name: str,
    item: Mapping[str, Any],
):
    """Build a resolver from explicit local configuration only."""

    if name == "agy":
        return None

    identity_file = item.get("account_identity_file")
    if identity_file is not None:
        identity_file = Path(_required_string(item, "account_identity_file")).expanduser()
    identity_paths = item.get("account_identity_paths", ())
    if not isinstance(identity_paths, (list, tuple)):
        raise ValueError("account_identity_paths must be an array")
    normalized_paths = []
    for path in identity_paths:
        if not isinstance(path, (list, tuple)) or not path:
            raise ValueError("account identity path is invalid")
        normalized_paths.append(tuple(_required_string({"part": part}, "part") for part in path))
    return resolver_for_tool(
        name,
        identity_file=identity_file,
        identity_paths=normalized_paths,
    )


def _read_config(path: Path) -> Mapping[str, Any]:
    raw = path.expanduser().read_bytes()
    if len(raw) > MAX_CONFIG_BYTES:
        raise ValueError("config is too large")
    value = json.loads(raw.decode("utf-8"))
    if not isinstance(value, Mapping):
        raise ValueError("config must be an object")
    required = ("state_path", "device_key", "install_secret_file", "providers")
    for key in required:
        if key not in value:
            raise KeyError(key)
    _validate_common_config(
        value, require_install_secret=True, require_providers=True
    )
    return value


def _read_flush_config(path: Path) -> Mapping[str, Any]:
    raw = path.expanduser().read_bytes()
    if len(raw) > MAX_CONFIG_BYTES:
        raise ValueError("config is too large")
    value = json.loads(raw.decode("utf-8"))
    if not isinstance(value, Mapping):
        raise ValueError("config must be an object")
    required = (
        "state_path",
        "device_key",
        "batch_secret_file",
        "recipient",
        "repository",
        "github_token_file",
    )
    for key in required:
        if key not in value:
            raise KeyError(key)
    _validate_common_config(
        value, require_install_secret=False, require_providers=False
    )
    _required_string(value, "batch_secret_file")
    _required_string(value, "recipient")
    _required_string(value, "repository")
    _required_string(value, "github_token_file")
    data_repository = value.get("data_repository")
    if data_repository is not None and not isinstance(data_repository, bool):
        raise ValueError("data_repository must be boolean")
    _optional_string(value, "code_repository", None)
    _optional_string(value, "expected_repository", None)
    return value


def _read_secret(path: Path) -> bytes:
    path = path.expanduser()
    if path.is_symlink():
        raise ValueError("secret file symlink is not allowed")
    metadata = path.expanduser().stat()
    if metadata.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise ValueError("secret file permissions are too broad")
    if os.name == "nt":
        _validate_windows_acl(path)
    value = path.expanduser().read_bytes()
    if not value or len(value) > 4096:
        raise ValueError("secret file size is invalid")
    return value.strip()


def _required_string(mapping: Mapping[str, Any], key: str) -> str:
    value = mapping.get(key)
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 4096
        or any(ord(character) < 0x20 for character in value)
    ):
        raise ValueError("configuration string is invalid")
    return value


def _backend(value: Any) -> str:
    if value is not None and (not isinstance(value, str) or not value):
        raise ValueError("scheduler backend is invalid")
    if isinstance(value, str) and value:
        return value
    system = platform.system().lower()
    if system == "darwin":
        return "launchd"
    if system == "windows":
        return "windows-task-scheduler"
    return "systemd"


def _strict_bool(mapping: Mapping[str, Any], key: str, default: bool) -> bool:
    value = mapping.get(key, default)
    if not isinstance(value, bool):
        raise ValueError("configuration boolean is invalid")
    return value


def _bounded_int(
    mapping: Mapping[str, Any],
    key: str,
    default: int,
    *,
    minimum: int,
    maximum: int = 31_536_000,
) -> int:
    value = mapping.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("configuration integer is invalid")
    if value < minimum or value > maximum:
        raise ValueError("configuration integer is out of range")
    return value


def _optional_string(
    mapping: Mapping[str, Any], key: str, default: Optional[str]
) -> Optional[str]:
    value = mapping.get(key, default)
    if value is None:
        return None
    return _required_string({key: value}, key)


def _validate_common_config(
    value: Mapping[str, Any],
    *,
    require_install_secret: bool,
    require_providers: bool,
) -> None:
    _required_string(value, "state_path")
    _required_string(value, "device_key")
    if require_install_secret:
        _required_string(value, "install_secret_file")
    if "account_secret_file" in value and value["account_secret_file"] is not None:
        _required_string(value, "account_secret_file")
    providers = value.get("providers")
    if require_providers and not isinstance(providers, Mapping):
        raise ValueError("providers configuration is required")
    _bounded_int(value, "interval_seconds", 3600, minimum=1)
    _bounded_int(value, "max_jitter_seconds", 300, minimum=0)
    _strict_bool(value, "enabled", True)
    _optional_string(value, "collector_version", "collector-runtime-v1")
    _optional_string(value, "managed_executable_version", None)
    backend = value.get("backend")
    if backend is not None:
        _backend(backend)
    lock_path = value.get("lock_path")
    if lock_path is not None:
        _required_string(value, "lock_path")
    for name, item in (providers or {}).items():
        if name not in PROVIDERS:
            raise ValueError("unknown provider configuration")
        if item is not None and not isinstance(item, Mapping):
            raise ValueError("provider configuration is invalid")
        if item is not None:
            _required_string(item, "root")
            if "account_identity_file" in item:
                _required_string(item, "account_identity_file")
            if "account_identity_paths" in item and not isinstance(
                item["account_identity_paths"], (list, tuple)
            ):
                raise ValueError("account_identity_paths must be an array")


def _validate_windows_acl(path: Path) -> None:
    """Reject inherited broad ACLs; Windows installers must set a narrow ACL."""

    try:
        result = subprocess.run(
            ["icacls", str(path)],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("windows ACL cannot be verified") from exc
    if result.returncode != 0:
        raise ValueError("windows ACL cannot be verified")
    lowered = result.stdout.lower()
    if "everyone:" in lowered or "users:" in lowered or "authenticated users:" in lowered:
        raise ValueError("secret ACL is too broad")


if __name__ == "__main__":
    raise SystemExit(main())
