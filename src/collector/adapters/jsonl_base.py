"""Common lifecycle for bounded append-only JSONL provider adapters."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Tuple

from src.model_registry import ModelRegistry, ModelSelection, ModelSelector, SourceFingerprint
from src.models import SourceReference

from .jsonl import (
    DEFAULT_MAX_RECORDS,
    DEFAULT_PROBE_LINES,
    discover_jsonl,
    opaque_key,
    source_reference,
)
from ..account_identity import AccountResolution, CallableAccountResolver


@dataclass(frozen=True)
class JsonlAdapterConfig:
    """Installation-local configuration; no source data is serialized."""

    roots: Tuple[Path, ...]
    device_key: str
    install_secret: bytes
    tool_installation_key: Optional[str] = None
    max_records: int = DEFAULT_MAX_RECORDS
    probe_lines: int = DEFAULT_PROBE_LINES
    account_resolver: Optional[Any] = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "roots", tuple(Path(root) for root in self.roots))
        object.__setattr__(self, "install_secret", bytes(self.install_secret))
        if not self.roots or not self.device_key or not self.install_secret:
            raise ValueError("roots, device_key and install_secret must not be empty")
        if self.tool_installation_key and not self.tool_installation_key.startswith("hmac:"):
            raise ValueError("tool_installation_key must be opaque")
        if self.max_records < 1 or self.probe_lines < 1:
            raise ValueError("JSONL bounds must be positive")


class JsonlAdapterBase:
    """Provider-specific adapters share discovery and model selection only."""

    name = "jsonl"
    source_schema_version = "jsonl-v1"
    source_namespace = "jsonl"

    def __init__(
        self,
        config: JsonlAdapterConfig,
        *,
        registry: Optional[ModelRegistry] = None,
    ) -> None:
        self.config = config
        self.selector = ModelSelector(registry or ModelRegistry.load())
        self.tool_installation_key = config.tool_installation_key or opaque_key(
            config.install_secret,
            self.name + "-installation",
            "|".join(str(root.expanduser().resolve()) for root in config.roots),
        )
        self._fingerprints: Dict[str, SourceFingerprint] = {}

    def discover_sources(self) -> Tuple[SourceReference, ...]:
        if not any(root.expanduser().exists() for root in self.config.roots):
            raise FileNotFoundError("provider JSONL root is not installed")
        paths = discover_jsonl(self.config.roots)
        return tuple(
            source_reference(
                path,
                secret=self.config.install_secret,
                source_schema_version=self.source_schema_version,
                namespace=self.source_namespace,
            )
            for path in paths
        )

    def select_model(
        self,
        fingerprint: SourceFingerprint,
        *,
        allow_fallback: bool = False,
    ) -> ModelSelection:
        return self.selector.select(fingerprint, allow_fallback=allow_fallback)

    def _path_for_source(self, source: SourceReference) -> Path:
        if source.local_locator is None:
            raise ValueError("source has no local locator")
        raw_path = Path(source.local_locator).expanduser()
        if raw_path.is_symlink():
            raise PermissionError("JSONL symlink source is not allowed")
        path = raw_path.resolve()
        roots = []
        for root in self.config.roots:
            if root.is_symlink():
                continue
            resolved_root = root.expanduser().resolve()
            if path == resolved_root or resolved_root in path.parents:
                roots.append(resolved_root)
        if not roots:
            raise PermissionError("JSONL source escapes configured roots")
        expected = opaque_key(
            self.config.install_secret,
            self.source_namespace + "-source",
            str(path),
        )
        if expected != source.source_key or source.source_kind != "jsonl":
            raise ValueError("source locator does not match source key")
        return path

    def _account_resolution(self, record: Mapping[str, Any]) -> AccountResolution:
        resolver = self.config.account_resolver
        if resolver is None:
            return AccountResolution.unconfigured()
        if hasattr(resolver, "resolve"):
            result = resolver.resolve(record)
        elif callable(resolver):
            result = CallableAccountResolver(resolver, None).resolve(record)
        else:
            raise TypeError("account resolver must be callable or resolve-capable")
        if not isinstance(result, AccountResolution):
            raise TypeError("account resolver returned an invalid result")
        return result

    def _account_for(self, record: Mapping[str, Any]) -> Optional[str]:
        resolution = self._account_resolution(record)
        return resolution.identity
