"""Transport abstraction and reliable local outbox flush orchestration."""

from __future__ import annotations

import sqlite3
import uuid
from dataclasses import dataclass
import math
from pathlib import Path
from typing import Optional, Protocol, Sequence, Tuple

from .batch import (
    BatchBuilder,
    BatchError,
    BatchConflict,
    BatchLedgerItem,
    BatchTooLarge,
    BatchStore,
    EncryptedBatch,
)
from .diagnostics import utc_now
from .lock import AdvisoryLock, LockUnavailable
from .outbox import OutboxItem, OutboxStore, transaction


class TransportError(RuntimeError):
    """Safe, retryable/non-retryable transport failure."""

    def __init__(
        self,
        code: str,
        *,
        retryable: bool = True,
        retry_after_seconds: Optional[float] = None,
    ) -> None:
        if not code or len(code) > 80 or not all(
            character.isalnum() or character in "._:-" for character in code
        ):
            raise ValueError("invalid transport error code")
        super().__init__(code)
        self.code = code
        self.retryable = retryable
        if retry_after_seconds is not None and (
            not math.isfinite(retry_after_seconds)
            or retry_after_seconds < 0
            or retry_after_seconds > 86400
        ):
            raise ValueError("invalid retry delay")
        self.retry_after_seconds = retry_after_seconds


class RepositoryRejected(TransportError):
    """The configured repository is not an authorized private data repository."""

    def __init__(self, code: str = "repository_rejected") -> None:
        super().__init__(code, retryable=False)


class TransportConflict(TransportError):
    """Remote content for a stable batch ID differs from the local hash."""

    def __init__(self, code: str = "batch_hash_conflict") -> None:
        super().__init__(code, retryable=False)


@dataclass(frozen=True)
class TransportReceipt:
    batch_id: str
    repository: str
    branch: str
    payload_hash: str
    ciphertext_hash: str
    manifest_hash: str
    remote_revision: Optional[str] = None
    idempotent: bool = False


class BatchTransport(Protocol):
    """Push ciphertext only; implementations must never receive plaintext events."""

    def push(self, batch: BatchLedgerItem) -> TransportReceipt:
        ...


@dataclass(frozen=True)
class FlushSummary:
    attempted_batches: int = 0
    sent_batches: int = 0
    retry_batches: int = 0
    conflict_batches: int = 0
    dead_letter_batches: int = 0
    sent_events: int = 0
    error_codes: Tuple[str, ...] = ()


class BatchFlushRunner:
    """Persist a batch before push and mark source outbox rows only after receipt."""

    def __init__(
        self,
        connection: sqlite3.Connection,
        transport: BatchTransport,
        builder: BatchBuilder,
        recipient,
        *,
        device_branch: str,
        max_events_per_batch: int = 500,
        max_batches_per_flush: int = 10,
        max_attempts: int = 5,
        lock_path: Optional[str] = None,
    ) -> None:
        if max_events_per_batch < 1 or max_batches_per_flush < 1 or max_attempts < 1:
            raise ValueError("batch limits must be positive")
        self.connection = connection
        self.transport = transport
        self.builder = builder
        self.recipient = recipient
        self.device_branch = device_branch
        self.max_events_per_batch = max_events_per_batch
        self.max_batches_per_flush = max_batches_per_flush
        self.max_attempts = max_attempts
        self.owner = "flush:" + uuid.uuid4().hex
        self.lock_path = Path(lock_path) if lock_path else _database_lock_path(connection)
        self.batch_store = BatchStore(connection)
        self.outbox_store = OutboxStore(connection)
        self.batch_store.ensure_schema()

    def flush(self) -> FlushSummary:
        if self.lock_path is None:
            return self._flush_unlocked()
        lock = AdvisoryLock(self.lock_path)
        try:
            handle = lock.try_acquire()
        except LockUnavailable:
            return _summary(0, 0, 0, 0, 0, 0, ["flush_lock_unavailable"])
        if handle is None:
            return _summary(0, 0, 0, 0, 0, 0, ["flush_locked"])
        try:
            return self._flush_unlocked()
        finally:
            handle.release()

    def _flush_unlocked(self) -> FlushSummary:
        attempted = sent = retries = conflicts = dead_letters = sent_events = 0
        error_codes = []
        # Retry persisted ciphertext before creating a new batch. This is what
        # makes a key rotation or newly-arrived outbox event unable to replace
        # an older failed batch.
        for ledger in self.batch_store.pending(self.max_batches_per_flush):
            if attempted >= self.max_batches_per_flush:
                break
            with transaction(self.connection):
                claimed = self.batch_store.claim(ledger.batch_id, self.owner)
            if claimed is None:
                continue
            attempted += 1
            result = self._send_ledger(claimed)
            sent += result[0]
            retries += result[1]
            conflicts += result[2]
            sent_events += result[3]
            dead_letters += result[5]
            if result[4]:
                error_codes.append(result[4])

        remaining = self.max_batches_per_flush - attempted
        if remaining <= 0:
            return _summary(
                attempted,
                sent,
                retries,
                conflicts,
                dead_letters,
                sent_events,
                error_codes,
            )
        pending_items = self.outbox_store.pending(
            limit=self.max_events_per_batch
        )
        if not pending_items:
            return _summary(
                attempted,
                sent,
                retries,
                conflicts,
                dead_letters,
                sent_events,
                error_codes,
            )
        batch_items = pending_items[: self.max_events_per_batch]
        build_items = batch_items
        try:
            batch = self._build_fitting_batch(batch_items)
            build_items = tuple(batch[1])
            batch = batch[0]
            with transaction(self.connection):
                ledger = self.batch_store.persist(batch)
                ledger = self.batch_store.claim(ledger.batch_id, self.owner)
            if ledger is None:
                raise BatchConflict("batch claim lost race")
        except BatchConflict:
            attempted += 1
            conflicts += 1
            error_codes.append("batch_hash_conflict")
            return _summary(
                attempted,
                sent,
                retries,
                conflicts,
                dead_letters,
                sent_events,
                error_codes,
            )
        except BatchTooLarge as exc:
            attempted += 1
            offending = tuple(exc.offending)
            if not offending and len(build_items) == 1:
                offending = tuple(build_items)
            if offending:
                with transaction(self.connection):
                    self._mark_outbox_items_dead(offending, exc.args[0])
                dead_letters += 1
            error_codes.append(str(exc))
            return _summary(
                attempted,
                sent,
                retries,
                conflicts,
                dead_letters,
                sent_events,
                error_codes,
            )
        except BatchError as exc:
            attempted += 1
            error_code = str(exc) or "batch_invalid"
            offending = tuple(getattr(exc, "offending", ()))
            if not offending and len(build_items) == 1:
                offending = tuple(build_items)
            if offending:
                with transaction(self.connection):
                    self._mark_outbox_items_dead(offending, error_code)
                dead_letters += 1
            error_codes.append(error_code)
            return _summary(
                attempted,
                sent,
                retries,
                conflicts,
                dead_letters,
                sent_events,
                error_codes,
            )
        attempted += 1
        result = self._send_ledger(ledger)
        sent += result[0]
        retries += result[1]
        conflicts += result[2]
        sent_events += result[3]
        dead_letters += result[5]
        if result[4]:
            error_codes.append(result[4])
        return _summary(
            attempted,
            sent,
            retries,
            conflicts,
            dead_letters,
            sent_events,
            error_codes,
        )

    def _build_fitting_batch(
        self,
        items: Sequence[OutboxItem],
    ) -> Tuple[EncryptedBatch, Tuple[OutboxItem, ...]]:
        """Fit the largest prefix under byte limits without dropping valid events."""

        candidate = tuple(items)
        while candidate:
            try:
                return (
                    self.builder.build(
                        candidate,
                        self.recipient,
                        device_branch=self.device_branch,
                    ),
                    candidate,
                )
            except BatchTooLarge:
                if len(candidate) == 1:
                    raise
                candidate = candidate[: max(1, len(candidate) // 2)]
        raise BatchError("batch_has_no_events")

    def _send_ledger(self, ledger: BatchLedgerItem):
        try:
            receipt = self.transport.push(ledger)
            if (
                receipt.batch_id != ledger.batch_id
                or receipt.payload_hash != ledger.payload_hash
                or receipt.ciphertext_hash != ledger.ciphertext_hash
                or receipt.manifest_hash != ledger.manifest_hash
                or receipt.branch != ledger.device_branch
                or not receipt.repository
            ):
                raise TransportConflict()
            refs = self.batch_store.item_refs(ledger.batch_id)
            with transaction(self.connection):
                self.batch_store.mark_sent(
                    ledger.batch_id,
                    repository=receipt.repository,
                    branch=receipt.branch,
                    payload_hash=receipt.payload_hash,
                    ciphertext_hash=receipt.ciphertext_hash,
                    manifest_hash=receipt.manifest_hash,
                    remote_revision=receipt.remote_revision,
                    owner=self.owner,
                    claim_revision=ledger.claim_revision,
                )
                self._mark_outbox_refs_sent(refs)
            return 1, 0, 0, len(refs), None, 0
        except BatchConflict:
            self._mark_permanent_failure(ledger, "batch_hash_conflict")
            return 0, 0, 1, 0, "batch_hash_conflict", 0
        except TransportConflict as exc:
            self._mark_permanent_failure(ledger, exc.code)
            return 0, 0, 1, 0, exc.code, 0
        except TransportError as exc:
            if exc.retryable:
                if ledger.attempt_count + 1 >= self.max_attempts:
                    refs = self.batch_store.item_refs(ledger.batch_id)
                    try:
                        with transaction(self.connection):
                            self.batch_store.mark_dead_letter(
                                ledger.batch_id,
                                exc.code,
                                owner=self.owner,
                                claim_revision=ledger.claim_revision,
                            )
                            self._mark_outbox_refs_dead(refs, exc.code)
                    except BatchConflict:
                        return 0, 0, 0, 0, None, 0
                    return 0, 0, 0, 0, exc.code, 1
                try:
                    with transaction(self.connection):
                        self.batch_store.mark_retry(
                            ledger.batch_id,
                            exc.code,
                            delay_seconds=self._retry_delay(ledger, exc),
                            owner=self.owner,
                            claim_revision=ledger.claim_revision,
                        )
                except BatchConflict:
                    return 0, 0, 0, 0, None, 0
                return 0, 1, 0, 0, exc.code, 0
            self._mark_permanent_failure(ledger, exc.code)
            return 0, 0, 1, 0, exc.code, 0
        except Exception:
            if ledger.attempt_count + 1 >= self.max_attempts:
                refs = self.batch_store.item_refs(ledger.batch_id)
                try:
                    with transaction(self.connection):
                        self.batch_store.mark_dead_letter(
                            ledger.batch_id,
                            "transport_error",
                            owner=self.owner,
                            claim_revision=ledger.claim_revision,
                        )
                        self._mark_outbox_refs_dead(refs, "transport_error")
                except BatchConflict:
                    return 0, 0, 0, 0, None, 0
                return 0, 0, 0, 0, "transport_error", 1
            try:
                with transaction(self.connection):
                    self.batch_store.mark_retry(
                        ledger.batch_id,
                        "transport_error",
                        delay_seconds=self._retry_delay(ledger, None),
                        owner=self.owner,
                        claim_revision=ledger.claim_revision,
                    )
            except BatchConflict:
                return 0, 0, 0, 0, None, 0
            return 0, 1, 0, 0, "transport_error", 0

    def _mark_outbox_refs_sent(self, refs: Sequence[Tuple[str, int, str]]) -> None:
        for event_id, event_version, revision_hash in refs:
            result = self.connection.execute(
                """UPDATE event_outbox SET state='sent', updated_at=?
                     WHERE event_id=? AND event_version=? AND revision_hash=?
                       AND state IN ('pending', 'retry')""",
                (utc_now().isoformat(), event_id, event_version, revision_hash),
            )
            if result.rowcount != 1:
                raise RuntimeError("outbox_sent_transition_conflict")

    def _mark_outbox_refs_dead(
        self,
        refs: Sequence[Tuple[str, int, str]],
        error_code: str,
    ) -> None:
        for event_id, event_version, revision_hash in refs:
            result = self.connection.execute(
                """UPDATE event_outbox SET state='dead_letter', last_error_code=?,
                     updated_at=? WHERE event_id=? AND event_version=?
                     AND revision_hash=? AND state IN ('pending', 'retry', 'sending')""",
                (
                    error_code,
                    utc_now().isoformat(),
                    event_id,
                    event_version,
                    revision_hash,
                ),
            )
            if result.rowcount != 1:
                raise RuntimeError("outbox_dead_letter_transition_conflict")

    def _mark_outbox_items_dead(
        self,
        items: Sequence[OutboxItem],
        error_code: str,
    ) -> None:
        for item in items:
            self.outbox_store.mark_dead_letter(item, error_code)

    def _retry_delay(
        self,
        ledger: BatchLedgerItem,
        error: Optional[TransportError],
    ) -> float:
        if error is not None and error.retry_after_seconds is not None:
            return error.retry_after_seconds
        return 0.0

    def _mark_permanent_failure(self, ledger: BatchLedgerItem, error_code: str) -> None:
        refs = self.batch_store.item_refs(ledger.batch_id)
        try:
            with transaction(self.connection):
                self.batch_store.mark_conflict(
                    ledger.batch_id,
                    error_code,
                    owner=self.owner,
                    claim_revision=ledger.claim_revision,
                )
                self._mark_outbox_refs_dead(refs, error_code)
        except BatchConflict:
            current = self.batch_store.get(ledger.batch_id)
            if current is None or current.state in ("sent", "conflict", "dead_letter"):
                return
            raise


def _summary(
    attempted,
    sent,
    retries,
    conflicts,
    dead_letters,
    sent_events,
    error_codes,
):
    return FlushSummary(
        attempted_batches=attempted,
        sent_batches=sent,
        retry_batches=retries,
        conflict_batches=conflicts,
        dead_letter_batches=dead_letters,
        sent_events=sent_events,
        error_codes=tuple(sorted(set(error_codes))),
    )


def _database_lock_path(connection: sqlite3.Connection) -> Optional[Path]:
    """Derive the install lock beside a file-backed SQLite database."""

    rows = connection.execute("PRAGMA database_list").fetchall()
    for row in rows:
        if row[1] == "main" and row[2] and row[2] != ":memory:":
            return Path(str(row[2])).with_suffix(".lock")
    return None
