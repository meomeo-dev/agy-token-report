"""Provider-isolated orchestration for local collection."""

from __future__ import annotations

import dataclasses
import sqlite3
import uuid
from typing import Dict, Iterable, Mapping, Optional, Tuple

from src.model_registry import ModelSelection
from src.models import CollectionRun, SourceCursor, SourceReference

from .contracts import (
    CollectionOptions,
    CollectionSummary,
    ProviderAdapter,
    SourceBatch,
)
from .account_identity import AccountBindingStore
from .cursor import (
    CursorStore,
    QuarantineRecord,
    QuarantineStore,
    derive_cursor_key,
    derive_device_key,
    derive_opaque_key,
    derive_quarantine_key,
    open_state_database,
    validate_position_window,
)
from .diagnostics import (
    BatchContractError,
    CollectionRunStore,
    ParseDiagnostic,
    StateCommitError,
    utc_now,
)
from .outbox import OutboxStore, PayloadTooLarge, serialize_event, transaction
from .privacy import PrivacyProjector, PrivacyViolation


class CollectorRuntime:
    """Run adapters while preserving outbox-before-cursor ordering."""

    def __init__(
        self,
        state_path: str,
        *,
        device_key: str,
        install_secret: bytes,
        account_secret: Optional[bytes] = None,
        tool_installation_key: Optional[str] = None,
        privacy_profiles: Mapping[str, object],
        options: Optional[CollectionOptions] = None,
    ) -> None:
        if not device_key:
            raise ValueError("device_key must not be empty")
        self.install_secret = bytes(install_secret)
        if not self.install_secret:
            raise ValueError("install_secret must not be empty")
        self.configured_device_key = device_key
        self.device_key = derive_device_key(self.install_secret, device_key)
        self.connection = open_state_database(state_path)
        self.configured_tool_installation_key = tool_installation_key
        self.tool_installation_key = (
            derive_opaque_key(
                self.install_secret,
                "tool-installation",
                tool_installation_key,
            )
            if tool_installation_key and not _is_opaque_identity(tool_installation_key)
            else tool_installation_key
        )
        self.options = options or CollectionOptions()
        self.cursor_store = CursorStore(self.connection)
        self.outbox_store = OutboxStore(self.connection)
        self.quarantine_store = QuarantineStore(self.connection)
        self.run_store = CollectionRunStore(self.connection)
        self.binding_store = AccountBindingStore(self.connection, self.install_secret)
        hmac_secrets = {}
        if account_secret:
            hmac_secrets["account"] = bytes(account_secret)
        self.privacy_projector = PrivacyProjector(
            self.install_secret,
            hmac_secrets=hmac_secrets,
        )
        self.privacy_profiles = dict(privacy_profiles)

    def close(self) -> None:
        self.connection.close()

    def __enter__(self) -> "CollectorRuntime":
        return self

    def __exit__(self, _type, _value, _traceback) -> None:
        self.close()

    def collect_adapter(self, adapter: ProviderAdapter) -> CollectionSummary:
        run_id = "run:" + uuid.uuid4().hex
        started_at = utc_now()
        diagnostics = []
        accepted = rejected = errors = discovered = 0
        source_keys = []
        try:
            sources = tuple(adapter.discover_sources())
        except Exception as exc:
            diagnostic = self._diagnostic_for_exception(adapter.name, None, exc)
            diagnostics.append(diagnostic)
            errors += 1
            self._save_run(
                CollectionRun(
                    run_id=run_id,
                    provider=adapter.name,
                    status="failed",
                    started_at=started_at,
                    finished_at=utc_now(),
                    error_count=errors,
                    diagnostic_codes=(diagnostic.code,),
                )
            )
            if self.options.stop_on_provider_error:
                raise
            return CollectionSummary(
                provider=adapter.name,
                run_ids=(run_id,),
                error_count=errors,
                isolated=True,
                diagnostic_codes=(diagnostic.code,),
            )

        discovered = len(sources)
        if not sources:
            diagnostic = ParseDiagnostic(
                provider=adapter.name,
                code="empty_source",
                severity="info",
            )
            diagnostics.append(diagnostic)
            errors += 1
        for source in sources:
            # Collection-run state is durable control-plane data.  Keep the
            # adapter's opaque source key out of that table even if a future
            # adapter accidentally supplies a local-looking value.
            source_keys.append(
                derive_opaque_key(
                    self.install_secret,
                    "collection-source",
                    source.source_key,
                )
            )
            try:
                source_result = self._collect_source(adapter, source)
            except Exception as exc:
                diagnostic = self._diagnostic_for_exception(
                    adapter.name, self._diagnostic_source_key(source), exc
                )
                diagnostics.append(diagnostic)
                errors += 1
                if self.options.stop_on_provider_error:
                    raise
                continue
            accepted += source_result[0]
            rejected += source_result[1]
            errors += source_result[2]
            diagnostics.extend(source_result[3])

        status = "success"
        if errors and accepted:
            status = "partial"
        elif errors or rejected:
            status = "failed" if not accepted else "partial"
        diagnostic_codes = tuple(item.code for item in diagnostics)
        self._save_run(
            CollectionRun(
                run_id=run_id,
                provider=adapter.name,
                source_key=source_keys[0] if len(source_keys) == 1 else None,
                status=status,
                started_at=started_at,
                finished_at=utc_now(),
                discovered_count=discovered,
                parsed_count=accepted + rejected,
                accepted_count=accepted,
                rejected_count=rejected,
                error_count=errors,
                diagnostic_codes=diagnostic_codes,
            )
        )
        return CollectionSummary(
            provider=adapter.name,
            run_ids=(run_id,),
            accepted_events=accepted,
            rejected_events=rejected,
            error_count=errors,
            isolated=bool(errors and not accepted),
            diagnostic_codes=diagnostic_codes,
        )

    def collect_all(self, adapters: Iterable[ProviderAdapter]) -> Tuple[CollectionSummary, ...]:
        """Collect each provider independently; one failure cannot clear others."""

        summaries = []
        for adapter in adapters:
            summaries.append(self.collect_adapter(adapter))
        return tuple(summaries)

    def _collect_source(
        self,
        adapter: ProviderAdapter,
        source: SourceReference,
    ) -> Tuple[int, int, int, Tuple[ParseDiagnostic, ...]]:
        fingerprint = adapter.fingerprint_source(source)
        selection = adapter.select_model(
            fingerprint,
            allow_fallback=self.options.allow_fallback,
        )
        if selection.status not in ("matched", "fallback"):
            return (
                0,
                0,
                1,
                (
                    self._diagnostic_for_selection(
                        adapter.name, self._diagnostic_source_key(source), selection
                    ),
                ),
            )
        generation = (
            source.source_generation
            or fingerprint.source_generation
            or "unknown"
        )
        cursor_key = derive_cursor_key(
            self.install_secret,
            self.device_key,
            self.tool_installation_key,
            source.source_key,
            generation,
        )
        cursor = self.cursor_store.get(cursor_key)
        batch = adapter.read_incremental(source, cursor, selection)
        self._validate_batch(adapter, source, fingerprint, selection, batch)
        if cursor is not None and cursor.fingerprint_digest not in (None, fingerprint.digest):
            raise BatchContractError("cursor fingerprint mismatch")
        upper_bound = batch.position_upper_bound or batch.next_position
        if batch.position_order != "numeric-lexicographic":
            raise BatchContractError("opaque position order is not supported")
        validate_position_window(
            cursor.position if cursor is not None else None,
            batch.next_position,
            upper_bound,
        )
        if len(batch.events) > self.options.max_events_per_source:
            raise ValueError("event batch exceeds configured bound")
        projected = []
        privacy_by_event: Dict[str, Mapping[str, object]] = {}
        diagnostics = list(batch.diagnostics)
        rejected = 0
        quarantines = []
        for diagnostic in diagnostics:
            if diagnostic.code not in ("partial_parse", "schema_mismatch"):
                continue
            if diagnostic.record_index is None:
                continue
            position = {"record_index": diagnostic.record_index}
            quarantines.append(
                QuarantineRecord(
                    quarantine_key=derive_quarantine_key(
                        self.install_secret,
                        adapter.name,
                        source.source_key,
                        generation,
                        position,
                    ),
                    provider=adapter.name,
                    source_key=derive_opaque_key(
                        self.install_secret,
                        "quarantine-source",
                        source.source_key,
                    ),
                    source_generation=generation,
                    position=position,
                    reason_code=diagnostic.code,
                    event_id_hash=None,
                    state="open",
                )
            )
        profile = self.privacy_profiles.get(adapter.name)
        if profile is None:
            raise PrivacyViolation("missing privacy profile")
        for index, event in enumerate(batch.events):
            try:
                event = dataclasses.replace(
                    event,
                    device_id=self.device_key,
                    event_version=self.outbox_store.next_event_version(
                        event.event_id, event.revision_hash
                    ),
                    model_versions=selection.model_versions,
                    model_selection_status=selection.status,
                )
                # Serialize once at the boundary so an oversized event becomes
                # a terminal quarantine fact instead of aborting the whole batch.
                projection = self.privacy_projector.project_event(event, profile)
                serialize_event(projection.event, projection.metadata)
                if projection.event.account_status not in ("identified", "unknown"):
                    diagnostics.append(
                        ParseDiagnostic(
                            provider=adapter.name,
                            source_key=self._diagnostic_source_key(source),
                            code="account_resolution_failed",
                            detail=projection.event.account_status,
                            record_index=index,
                        )
                    )
            except PayloadTooLarge:
                rejected += 1
                reason_code = "event_too_large"
                position = self._event_position(batch, index)
                identity = event.event_id or "index:%d" % index
                quarantines.append(
                    self._quarantine_record(
                        adapter.name,
                        source,
                        generation,
                        position,
                        identity,
                        reason_code,
                    )
                )
                diagnostics.append(
                    ParseDiagnostic(
                        provider=adapter.name,
                        source_key=self._diagnostic_source_key(source),
                        code=reason_code,
                        record_index=index,
                    )
                )
                continue
            except (PrivacyViolation, ValueError):
                rejected += 1
                position = self._event_position(batch, index)
                identity = event.event_id or "index:%d" % index
                quarantines.append(
                    self._quarantine_record(
                        adapter.name,
                        source,
                        generation,
                        position,
                        identity,
                        "privacy_rejected",
                    )
                )
                diagnostics.append(
                    ParseDiagnostic(
                        provider=adapter.name,
                        source_key=self._diagnostic_source_key(source),
                        code="privacy_rejected",
                        record_index=index,
                    )
                )
                continue
            projected.append(projection.event)
            privacy_by_event[projection.event.event_id] = projection.metadata

        next_cursor = SourceCursor(
            cursor_key=cursor_key,
            provider=adapter.name,
            source_key=source.source_key,
            source_generation=generation,
            position=dict(batch.next_position),
            fingerprint_digest=fingerprint.digest,
            updated_at=utc_now(),
        )
        try:
            with transaction(self.connection):
                try:
                    bound_events = []
                    for event in projected:
                        binding = self.binding_store.observe(event)
                        if binding is not None:
                            event = dataclasses.replace(
                                event,
                                binding_key=binding.binding_key,
                            )
                        bound_events.append(event)
                    self.outbox_store.enqueue_many(bound_events, privacy_by_event)
                    for quarantine in quarantines:
                        self.quarantine_store.record(
                            quarantine,
                            diagnostic={"reason": quarantine.reason_code},
                        )
                except Exception as exc:
                    raise StateCommitError("outbox_commit_failed") from exc
                try:
                    self.cursor_store.save(next_cursor)
                except Exception as exc:
                    raise StateCommitError("cursor_commit_failed") from exc
        except StateCommitError:
            raise
        return len(projected), rejected, 0, tuple(diagnostics)

    @staticmethod
    def _event_position(batch: SourceBatch, index: int) -> Mapping[str, int]:
        if batch.event_positions:
            return dict(batch.event_positions[index])
        return {"record_index": index}

    def _quarantine_record(
        self,
        provider: str,
        source: SourceReference,
        generation: str,
        position: Mapping[str, int],
        identity: str,
        reason_code: str,
    ) -> QuarantineRecord:
        return QuarantineRecord(
            quarantine_key=derive_quarantine_key(
                self.install_secret,
                provider,
                source.source_key,
                generation,
                position,
                identity,
            ),
            provider=provider,
            source_key=derive_opaque_key(
                self.install_secret,
                "quarantine-source",
                source.source_key,
            ),
            source_generation=generation,
            position=position,
            reason_code=reason_code,
            event_id_hash=derive_opaque_key(
                self.install_secret, "quarantine-event", identity
            ),
            state="open",
        )

    def _validate_batch(
        self,
        adapter: ProviderAdapter,
        source: SourceReference,
        fingerprint,
        selection: ModelSelection,
        batch: SourceBatch,
    ) -> None:
        """Validate adapter output before any event can reach privacy projection."""

        if not isinstance(batch, SourceBatch):
            raise BatchContractError("batch type mismatch")
        if batch.provider != adapter.name:
            raise BatchContractError("batch provider mismatch")
        if batch.source.source_key != source.source_key:
            raise BatchContractError("batch source mismatch")
        if batch.source.source_kind != source.source_kind:
            raise BatchContractError("batch source kind mismatch")
        if (
            source.source_generation
            and batch.source.source_generation
            and source.source_generation != batch.source.source_generation
        ):
            raise BatchContractError("batch source generation mismatch")
        if batch.fingerprint.digest != fingerprint.digest:
            raise BatchContractError("batch fingerprint mismatch")
        if batch.selection != selection:
            raise BatchContractError("batch selection mismatch")
        for event in batch.events:
            if not event.event_id or not event.revision_hash:
                raise BatchContractError("event identity missing")
            if event.event_version < 1:
                raise BatchContractError("event version invalid")
            if event.source.source_key != source.source_key:
                raise BatchContractError("event source mismatch")
            if event.source.source_kind != source.source_kind:
                raise BatchContractError("event source kind mismatch")
            if event.provider != adapter.name or not event.client:
                raise BatchContractError("event provider/client mismatch")
            if event.device_key not in (self.device_key, self.configured_device_key):
                raise BatchContractError("event device mismatch")
            if (
                self.tool_installation_key
                and event.tool_installation_key
                and event.tool_installation_key
                not in (self.tool_installation_key, self.configured_tool_installation_key)
            ):
                raise BatchContractError("event installation mismatch")

    def _save_run(self, run: CollectionRun) -> None:
        with transaction(self.connection):
            self.run_store.save(run)

    @staticmethod
    def _diagnostic_for_selection(
        provider: str,
        source_key: str,
        selection: ModelSelection,
    ) -> ParseDiagnostic:
        code = {
            "unknown": "model_unknown",
            "ambiguous": "model_ambiguous",
            "incompatible": "model_incompatible",
        }.get(selection.status, "schema_mismatch")
        return ParseDiagnostic(
            provider=provider,
            source_key=source_key,
            code=code,
            detail=selection.status,
        )

    def _diagnostic_source_key(self, source: SourceReference) -> str:
        """Return a stable opaque key for diagnostics and collection metadata."""

        return derive_opaque_key(
            self.install_secret,
            "diagnostic-source",
            source.source_key,
        )

    @staticmethod
    def _diagnostic_for_exception(
        provider: str,
        source_key: Optional[str],
        error: Exception,
    ) -> ParseDiagnostic:
        if isinstance(error, PermissionError):
            code = "permission_denied"
        elif isinstance(error, StateCommitError):
            code = error.code
        elif isinstance(error, BatchContractError):
            code = "batch_contract_mismatch"
        elif isinstance(error, (ValueError, TypeError)) and "cursor" in str(error).lower():
            code = "cursor_invalid"
        elif isinstance(error, PayloadTooLarge):
            code = "event_too_large"
        elif isinstance(error, FileNotFoundError):
            code = "not_installed"
        elif isinstance(error, sqlite3.DatabaseError):
            code = "source_unavailable"
        elif isinstance(error, PrivacyViolation):
            code = "privacy_rejected"
        else:
            code = "provider_error"
        return ParseDiagnostic(
            provider=provider,
            source_key=source_key,
            code=code,
            detail=type(error).__name__,
            severity="error",
        )

    def recent_runs(self, limit: int = 50) -> Tuple[CollectionRun, ...]:
        return self.run_store.recent(limit)


def _is_opaque_identity(value: str) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 69
        and value.startswith("hmac:")
        and all(character in "0123456789abcdef" for character in value[5:])
    )
