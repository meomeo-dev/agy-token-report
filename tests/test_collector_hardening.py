import dataclasses
import hashlib
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from email.message import Message
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from src.collector import (
    AdvisoryLock,
    BatchBuilder,
    BatchFlushRunner,
    CollectionOptions,
    CollectorRuntime,
    SourceBatch,
    TransportConflict,
    TransportError,
    TransportReceipt,
    RepositoryRejected,
    derive_cursor_key,
    open_state_database,
)
from src.collector.cursor import CursorConflictError, CursorStore, QuarantineRecord, StateMigrationError
from src.collector.outbox import PayloadTooLarge, serialize_event
from src.collector.batch import BatchError, _bounded_gzip_decompress
from src.collector.transport_github import (
    GitHubTransport,
    GitHubTransportConfig,
    RepositoryInfo,
    UrllibGitHubApi,
)
from src.collector.adapters.jsonl import discover_jsonl
from src.model_registry import ModelRegistry, ModelSelector, build_fingerprint
from src.models import (
    ModelProjectionVersions,
    PrivacyProfile,
    RawAttributeEvent,
    SourceReference,
    TokenUsage,
)

GENERATION_1 = "hmac:" + "1" * 64
GENERATION_2 = "hmac:" + "2" * 64


def _projection():
    return ModelProjectionVersions(
        source_model_version="hardening-v1",
        canonical_schema_version="raw_event_v1",
        privacy_policy_version="hardening-v1",
        storage_schema_version="storage-v1",
        analytical_projection_version="analysis-v1",
        registry_revision="hardening-registry-v1",
    )


def _selection():
    fingerprint = build_fingerprint("hardening", "jsonl", {"kind": "string"})
    registry = ModelRegistry.from_mapping(
        {
            "registry_revision": "hardening-registry-v1",
            "models": [
                {
                    "model_id": "hardening-v1",
                    "tool": "hardening",
                    "source_kind": "jsonl",
                    "status": "active",
                    "priority": 1,
                    "match": {"all": [{"field": "kind", "type": "string"}]},
                    "projection": dataclasses.asdict(_projection()),
                }
            ],
        }
    )
    return fingerprint, ModelSelector(registry).select(fingerprint)


def _event(event_id, revision="revision-1", *, oversized=False):
    timestamp = datetime(2026, 8, 20, tzinfo=timezone.utc)
    attributes = {"kind": "usage", "session_id": "account-local"}
    if oversized:
        attributes["kind"] = "x" * (300 * 1024)
    return RawAttributeEvent(
        event_id="hmac:" + hashlib.sha256(event_id.encode()).hexdigest(),
        event_version=1,
        revision_hash=hashlib.sha256(revision.encode()).hexdigest(),
        event_type="model_usage",
        event_time=timestamp,
        observed_at=timestamp,
        device_id="configured-device",
        provider="hardening",
        client="hardening-cli",
        source=SourceReference(
            source_kind="jsonl",
            source_key="opaque-source",
            source_generation=GENERATION_1,
        ),
        observation_mode="delta",
        parser_version="hardening-parser",
        model_versions=_projection(),
        usage=TokenUsage(input_tokens=1, output_tokens=2),
        attributes=attributes,
    )


class SequenceAdapter:
    name = "hardening"

    def __init__(self, events):
        self.events = tuple(events)
        self.source = SourceReference(
            source_kind="jsonl",
            source_key="opaque-source",
            source_generation=GENERATION_1,
        )
        self.fingerprint, self.selection = _selection()

    def discover_sources(self):
        return (self.source,)

    def fingerprint_source(self, source):
        return self.fingerprint

    def select_model(self, fingerprint, *, allow_fallback=False):
        return self.selection

    def read_incremental(self, source, cursor, selection):
        offset = cursor.position.get("offset", 0) if cursor else 0
        events = self.events[offset:]
        return SourceBatch(
            provider=self.name,
            source=source,
            fingerprint=self.fingerprint,
            selection=selection,
            events=events,
            next_position={"offset": len(self.events)},
            position_upper_bound={"offset": len(self.events)},
            event_positions=tuple({"offset": offset + i} for i in range(len(events))),
        )


class RevisionAdapter(SequenceAdapter):
    def __init__(self):
        super().__init__([_event("stable", "revision-1")])
        self.revised = False

    def read_incremental(self, source, cursor, selection):
        if self.revised:
            self.events = (_event("stable", "revision-2"),)
        return super().read_incremental(source, cursor, selection)


class PermanentFailureTransport:
    receipt_version = 2

    def __init__(self, error):
        self.error = error
        self.calls = 0

    def push(self, batch):
        self.calls += 1
        raise self.error


class ForgedReceiptTransport:
    receipt_version = 2

    def push(self, batch):
        return TransportReceipt(
            batch_id=batch.batch_id,
            repository="org/data",
            branch=batch.device_branch,
            payload_hash=batch.payload_hash,
            ciphertext_hash="0" * 64,
            manifest_hash=batch.manifest_hash,
        )


class TestCollectorHardening(unittest.TestCase):
    def _runtime(self, path=":memory:"):
        profile = PrivacyProfile(
            tool="hardening",
            policy_version="hardening-v1",
            keep_fields=("kind",),
            hmac_fields=("session_id",),
        )
        return CollectorRuntime(
            path,
            device_key="configured-device",
            install_secret=b"hardening-install-secret",
            privacy_profiles={"hardening": profile},
            options=CollectionOptions(max_events_per_source=100),
        )

    def test_mixed_rejection_advances_and_allows_following_event(self):
        adapter = SequenceAdapter(
            [_event("reject", "r1", oversized=True), _event("accept", "r1")]
        )
        with self._runtime() as runtime:
            first = runtime.collect_adapter(adapter)
            self.assertEqual((first.accepted_events, first.rejected_events), (1, 1))
            key = derive_cursor_key(
                b"hardening-install-secret",
                "configured-device",
                None,
                "opaque-source",
                GENERATION_1,
            )
            self.assertEqual(runtime.cursor_store.get(key).position, {"offset": 2})
            self.assertEqual(runtime.quarantine_store.count("open"), 1)
            adapter.events = adapter.events + (_event("after", "r1"),)
            second = runtime.collect_adapter(adapter)
            self.assertEqual(second.accepted_events, 1)
            self.assertEqual(runtime.outbox_store.pending_count(), 2)

    def test_revision_increments_event_version(self):
        adapter = RevisionAdapter()
        with self._runtime() as runtime:
            self.assertEqual(runtime.collect_adapter(adapter).accepted_events, 1)
            adapter.revised = True
            # Simulate a source rewrite with a fresh position window.
            adapter.source = dataclasses.replace(adapter.source, source_generation=GENERATION_2)
            adapter.events = (_event("stable", "revision-2"),)
            adapter.events = tuple(
                dataclasses.replace(item, source=adapter.source) for item in adapter.events
            )
            self.assertEqual(runtime.collect_adapter(adapter).accepted_events, 1)
            versions = [row[0] for row in runtime.connection.execute(
                "SELECT event_version FROM event_outbox ORDER BY event_version"
            )]
            self.assertEqual(versions, [1, 2])

    def test_migration_future_version_and_malformed_schema_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            future = Path(directory) / "future.db"
            connection = sqlite3.connect(future)
            connection.execute("PRAGMA user_version = 99")
            connection.commit()
            connection.close()
            with self.assertRaises(StateMigrationError):
                open_state_database(future)

            malformed = Path(directory) / "malformed.db"
            connection = sqlite3.connect(malformed)
            connection.execute("PRAGMA user_version = 0")
            connection.execute("CREATE TABLE source_cursor (cursor_key TEXT PRIMARY KEY)")
            connection.commit()
            connection.close()
            with self.assertRaises(StateMigrationError):
                open_state_database(malformed)
            connection = sqlite3.connect(malformed)
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 0)
            connection.close()

    def test_raw_device_key_and_event_limit_fail_closed(self):
        event = _event("too-large", oversized=True)
        projected = dataclasses.replace(event, device_id="hostname.example")
        with self.assertRaises(ValueError):
            serialize_event(projected)
        with self.assertRaises(PayloadTooLarge):
            serialize_event(dataclasses.replace(event, device_id="hmac:" + "a" * 64))

    def test_permanent_transport_error_reaches_terminal_state(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.db"
            connection = open_state_database(path)
            # Build a valid ledger through the normal builder, then insert its
            # source item so the runner exercises the real terminal transition.
            from tests.test_github_transport import outbox_item

            source_item = outbox_item("hmac:terminal")
            connection.execute(
                """INSERT INTO event_outbox (
                    event_id,event_version,revision_hash,payload_json,payload_hash,
                    state,attempt_count,next_attempt_at,last_error_code,created_at,updated_at
                ) VALUES (?,?,?,?,?,'pending',0,NULL,NULL,?,?)""",
                (
                    source_item.event_id,
                    source_item.event_version,
                    source_item.revision_hash,
                    source_item.payload_json,
                    source_item.payload_hash,
                    "2026-08-20T00:00:00+00:00",
                    "2026-08-20T00:00:00+00:00",
                ),
            )
            private, recipient = __import__(
                "src.collector.key_management", fromlist=["AnalysisPrivateKey"]
            ).AnalysisPrivateKey.generate("hardening")
            runner = BatchFlushRunner(
                connection,
                PermanentFailureTransport(TransportConflict("permanent")),
                BatchBuilder(b"hardening-batch"),
                recipient,
                device_branch="device-" + "a" * 64,
            )
            result = runner.flush()
            self.assertEqual(result.conflict_batches, 1)
            self.assertEqual(
                connection.execute("SELECT state FROM event_outbox").fetchone()[0],
                "dead_letter",
            )
            self.assertEqual(runner.transport.calls, 1)
            runner.flush()
            self.assertEqual(runner.transport.calls, 1)
            connection.close()

    def test_fingerprint_and_position_window_reject_stale_batches(self):
        adapter = SequenceAdapter([_event("one")])
        with self._runtime() as runtime:
            self.assertEqual(runtime.collect_adapter(adapter).accepted_events, 1)
            original_fingerprint = adapter.fingerprint

            def backwards(source, cursor, selection):
                return SourceBatch(
                    provider=adapter.name,
                    source=source,
                    fingerprint=adapter.fingerprint,
                    selection=selection,
                    next_position={"offset": 0},
                    position_upper_bound={"offset": 1},
                )

            adapter.read_incremental = backwards
            result = runtime.collect_adapter(adapter)
            self.assertEqual(result.diagnostic_codes, ("cursor_invalid",))
            key = derive_cursor_key(
                b"hardening-install-secret",
                "configured-device",
                None,
                "opaque-source",
                GENERATION_1,
            )
            self.assertEqual(runtime.cursor_store.get(key).position, {"offset": 1})

            adapter.fingerprint = dataclasses.replace(
                original_fingerprint, schema_digest="changed-fingerprint"
            )
            adapter.selection = dataclasses.replace(
                adapter.selection,
                source_fingerprint_digest=adapter.fingerprint.digest,
            )
            result = runtime.collect_adapter(adapter)
            self.assertEqual(result.diagnostic_codes, ("batch_contract_mismatch",))

    def test_jsonl_discovery_rejects_root_external_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "root"
            outside = Path(directory) / "outside.jsonl"
            root.mkdir()
            outside.write_text('{"type":"message"}\n')
            link = root / "linked.jsonl"
            try:
                link.symlink_to(outside)
            except (OSError, NotImplementedError):
                self.skipTest("symlink unavailable")
            self.assertEqual(discover_jsonl((root,)), ())

    def test_forged_ciphertext_receipt_cannot_mark_outbox_sent(self):
        from tests.test_github_transport import outbox_item
        from src.collector.key_management import AnalysisPrivateKey

        with tempfile.TemporaryDirectory() as directory:
            connection = open_state_database(Path(directory) / "state.db")
            item = outbox_item("hmac:forged")
            connection.execute(
                """INSERT INTO event_outbox (
                    event_id,event_version,revision_hash,payload_json,payload_hash,
                    state,attempt_count,next_attempt_at,last_error_code,created_at,updated_at
                ) VALUES (?,?,?,?,?,'pending',0,NULL,NULL,?,?)""",
                (
                    item.event_id,
                    item.event_version,
                    item.revision_hash,
                    item.payload_json,
                    item.payload_hash,
                    "2026-08-20T00:00:00+00:00",
                    "2026-08-20T00:00:00+00:00",
                ),
            )
            _private, recipient = AnalysisPrivateKey.generate("forged")
            runner = BatchFlushRunner(
                connection,
                ForgedReceiptTransport(),
                BatchBuilder(b"forged-batch"),
                recipient,
                device_branch="device-" + "a" * 64,
            )
            result = runner.flush()
            self.assertEqual(result.conflict_batches, 1)
            self.assertEqual(
                connection.execute("SELECT state FROM event_outbox").fetchone()[0],
                "dead_letter",
            )
            connection.close()

    def test_flush_uses_install_lock(self):
        from src.collector.key_management import AnalysisPrivateKey

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.db"
            connection = open_state_database(path)
            _private, recipient = AnalysisPrivateKey.generate("lock")
            runner = BatchFlushRunner(
                connection,
                PermanentFailureTransport(TransportConflict("locked-test")),
                BatchBuilder(b"lock-batch"),
                recipient,
                device_branch="device-" + "a" * 64,
            )
            lock = AdvisoryLock(path.with_suffix(".lock"))
            handle = lock.try_acquire()
            self.assertIsNotNone(handle)
            try:
                result = runner.flush()
                self.assertEqual(result.error_codes, ("flush_locked",))
                self.assertEqual(runner.transport.calls, 0)
            finally:
                handle.release()

    def test_cursor_compare_and_swap_cannot_move_backwards(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.db"
            first = open_state_database(path)
            key = derive_cursor_key(
                b"hardening-install-secret", "configured-device", None,
                "opaque-source", GENERATION_1,
            )
            base = __import__("src.models", fromlist=["SourceCursor"]).SourceCursor(
                cursor_key=key, provider="hardening", source_key="opaque-source",
                source_generation=GENERATION_1, position={"offset": 0},
            )
            CursorStore(first).save(base)
            first.close()
            gate = threading.Barrier(2)
            errors = []

            def save(offset):
                connection = open_state_database(path)
                store = CursorStore(connection)
                original_get = store.get

                def get(cursor_key):
                    value = original_get(cursor_key)
                    if value is not None and value.position == {"offset": 0}:
                        gate.wait(timeout=5)
                    return value
                store.get = get
                try:
                    store.save(
                        __import__("src.models", fromlist=["SourceCursor"]).SourceCursor(
                            cursor_key=key, provider="hardening", source_key="opaque-source",
                            source_generation=GENERATION_1, position={"offset": offset},
                        )
                    )
                except Exception as exc:
                    errors.append(exc)
                finally:
                    connection.close()

            threads = [
                threading.Thread(target=save, args=(2,)),
                threading.Thread(target=save, args=(1,)),
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=5)
            reader = open_state_database(path)
            position = CursorStore(reader).get(key).position
            self.assertEqual(position, {"offset": 2})
            self.assertTrue(all(isinstance(error, CursorConflictError) for error in errors))
            reader.close()

    def test_quarantine_transition_is_atomic_and_terminal(self):
        connection = open_state_database(":memory:")
        store = __import__("src.collector.cursor", fromlist=["QuarantineStore"]).QuarantineStore(connection)
        record = QuarantineRecord(
            quarantine_key="quarantine:" + "a" * 64,
            provider="hardening",
            source_key="hmac:" + "b" * 64,
            source_generation="hmac:" + "c" * 64,
            position={"offset": 1},
            reason_code="privacy_rejected",
            event_id_hash="hmac:" + "d" * 64,
            state="open",
        )
        self.assertTrue(store.record(record, diagnostic={"reason": "privacy_rejected"}))
        store.transition(record.quarantine_key, "open", "resolved")
        self.assertEqual(store.get(record.quarantine_key).state, "resolved")
        with self.assertRaises(ValueError):
            store.transition(record.quarantine_key, "resolved", "open")
        connection.close()

    def test_quarantine_diagnostic_is_allowlisted(self):
        connection = open_state_database(":memory:")
        store = __import__("src.collector.cursor", fromlist=["QuarantineStore"]).QuarantineStore(connection)
        record = QuarantineRecord(
            quarantine_key="quarantine:" + "e" * 64,
            provider="hardening",
            source_key="hmac:" + "f" * 64,
            source_generation="hmac:" + "0" * 64,
            position={"offset": 1},
            reason_code="privacy_rejected",
            event_id_hash=None,
            state="open",
        )
        with self.assertRaises(ValueError):
            store.record(record, diagnostic={"path": "/private/secret"})
        connection.close()

    def test_high_ratio_gzip_is_rejected_before_full_output(self):
        import gzip

        compressed = gzip.compress(b"x" * (4 * 1024 * 1024 + 1), mtime=0)
        with self.assertRaises(BatchError):
            _bounded_gzip_decompress(compressed)


class TestDownloadBoundary(unittest.TestCase):
    class Api:
        def repository(self, repository):
            return RepositoryInfo(repository, True, "main")

        def ref(self, repository, branch):
            return "root"

        def create_ref(self, repository, branch, commit_sha):
            raise AssertionError

        def read_file(self, repository, branch, path):
            return None

        def commit_files(self, repository, branch, base_commit_sha, files, message):
            raise AssertionError

    def test_collector_cannot_download_another_device_branch(self):
        transport = GitHubTransport(
            self.Api(),
            GitHubTransportConfig(repository="org/data", data_repository=True),
            device_key="device-a",
            branch_secret=b"branch-secret",
        )
        with self.assertRaises(RepositoryRejected):
            transport.download("batch-" + "a" * 64, branch="device-" + "b" * 64)

    def test_http_contract_enforces_body_limit_and_retry_after(self):
        api = UrllibGitHubApi(lambda: "token")
        with self.assertRaises(TransportError) as context:
            api._request("POST", "/test", {"value": "x" * (33 * 1024 * 1024)})
        self.assertEqual(context.exception.code, "github_request_too_large")

        headers = Message()
        headers["Retry-After"] = "7"
        error = HTTPError(
            "https://api.github.com/test",
            429,
            "rate limited",
            headers,
            None,
        )
        with patch("src.collector.transport_github.urlopen", side_effect=error):
            with self.assertRaises(TransportError) as context:
                api.repository("org/data")
        self.assertEqual(context.exception.code, "github_http_429")
        self.assertEqual(context.exception.retry_after_seconds, 7.0)


if __name__ == "__main__":
    unittest.main()
