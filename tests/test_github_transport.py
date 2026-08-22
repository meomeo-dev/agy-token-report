import hashlib
import json
import dataclasses
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from src.collector.batch import (
    BatchError,
    BatchBuilder,
    BatchConflict,
    BatchStore,
    decrypt_batch,
)
from src.collector.cursor import open_state_database
from src.collector.key_management import (
    AnalysisPrivateKey,
    EncryptionError,
    KeyRing,
    RecipientKey,
)
from src.collector.outbox import OutboxItem
from src.collector.transport import (
    BatchFlushRunner,
    RepositoryRejected,
    TransportConflict,
    TransportError,
    TransportReceipt,
)
from src.collector.transport_github import (
    GitHubTransport,
    GitHubTransportConfig,
    RemoteBatchFiles,
    RepositoryInfo,
    decrypt_remote_batch,
    opaque_device_branch,
)


SECRET = b"batch-secret"
BRANCH = "device-" + "a" * 64


def outbox_item(event_id, *, provider="pi", revision="revision-1", value=1):
    event_id = "hmac:" + hashlib.sha256(event_id.encode()).hexdigest()
    revision = hashlib.sha256(revision.encode()).hexdigest()
    payload = {
        "schema_version": "raw_event_v1",
        "event_id": event_id,
        "event_version": 1,
        "revision_hash": revision,
        "event_type": "model_usage",
        "event_time": "2026-08-20T00:00:00+00:00",
        "observed_at": "2026-08-20T00:00:01+00:00",
        "device_key": "hmac:device",
        "provider": provider,
        "client": provider,
        "source": {"source_kind": "jsonl", "source_generation": "hmac:g"},
        "observation_mode": "delta",
        "parser_version": "parser-1",
        "model_versions": {"registry_revision": "registry-1"},
        "model_selection_status": "matched",
        "account_key": "unknown",
        "account_status": "unknown",
        "tool_installation_key": "hmac:installation",
        "usage": {"input_tokens": value, "output_tokens": 1},
        "attributes": {"safe_bucket": value},
        "tool_events": [],
    }
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return OutboxItem(
        event_id=event_id,
        event_version=1,
        revision_hash=revision,
        payload_json=text,
        payload_hash=hashlib.sha256(text.encode()).hexdigest(),
        state="pending",
        attempt_count=0,
        next_attempt_at=None,
        last_error_code=None,
    )


class FakeTransport:
    def __init__(self, repository="org/data-events"):
        self.repository = repository
        self.calls = []
        self.failures = []

    def push(self, batch):
        self.calls.append(batch)
        if self.failures:
            failure = self.failures.pop(0)
            raise failure
        return TransportReceipt(
            batch_id=batch.batch_id,
            repository=self.repository,
            branch=batch.device_branch,
            payload_hash=batch.payload_hash,
            ciphertext_hash=batch.ciphertext_hash,
            manifest_hash=batch.manifest_hash,
            remote_revision="commit-1",
        )


class FakeGitHubApi:
    def __init__(self, *, private=True, full_name="org/data-events"):
        self.info = RepositoryInfo(full_name, private, "main")
        self.refs = {"main": "root-commit"}
        self.files = {}
        self.commits = 0

    def repository(self, repository):
        return self.info

    def ref(self, repository, branch):
        return self.refs.get(branch)

    def create_ref(self, repository, branch, commit_sha):
        if branch in self.refs:
            raise TransportConflict()
        self.refs[branch] = commit_sha

    def read_file(self, repository, branch, path):
        return self.files.get((branch, path))

    def commit_files(self, repository, branch, base_commit_sha, files, message):
        if self.refs.get(branch) != base_commit_sha:
            raise TransportConflict()
        self.commits += 1
        for path, content in files.items():
            self.files[(branch, path)] = content
        commit = "commit-%d" % self.commits
        self.refs[branch] = commit
        self.last_message = message
        return commit


class TestGithubTransport(unittest.TestCase):
    def test_envelope_round_trip_hides_plaintext_and_rejects_tamper(self):
        private, recipient = AnalysisPrivateKey.generate("key-1")
        item = outbox_item("hmac:event-1")
        batch = BatchBuilder(SECRET).build([item], recipient, device_branch=BRANCH)
        encoded = batch.payload_envelope + batch.manifest_envelope
        self.assertNotIn(b"safe_bucket", encoded)
        self.assertNotIn(b"event-1", encoded)
        self.assertTrue(decrypt_batch(batch, private)[0]["event_id"].startswith("hmac:"))
        tampered = bytearray(batch.payload_envelope)
        tampered[-1] ^= 1
        broken = batch.__class__(
            **{
                **batch.__dict__,
                "payload_envelope": bytes(tampered),
            }
        )
        with self.assertRaises(EncryptionError):
            decrypt_batch(broken, private)

    def test_key_ring_rotation_keeps_old_private_key_for_old_batches(self):
        old_private, old_recipient = AnalysisPrivateKey.generate("old-2026")
        new_private, new_recipient = AnalysisPrivateKey.generate("new-2026")
        ring = KeyRing(
            recipients={old_recipient.key_id: old_recipient, new_recipient.key_id: new_recipient},
            active_key_id=new_recipient.key_id,
        )
        self.assertEqual(ring.active.key_id, "new-2026")
        item = outbox_item("hmac:rotation")
        old_batch = BatchBuilder(SECRET).build([item], old_recipient, device_branch=BRANCH)
        new_batch = BatchBuilder(SECRET).build([item], new_recipient, device_branch=BRANCH)
        self.assertEqual(old_batch.batch_id, new_batch.batch_id)
        self.assertTrue(decrypt_batch(old_batch, old_private)[0]["event_id"].startswith("hmac:"))
        self.assertTrue(decrypt_batch(new_batch, new_private)[0]["event_id"].startswith("hmac:"))
        with self.assertRaises(EncryptionError):
            decrypt_batch(old_batch, new_private)

    def test_batch_store_detects_same_id_different_ciphertext(self):
        private, recipient = AnalysisPrivateKey.generate("key-1")
        first = BatchBuilder(SECRET).build([outbox_item("hmac:one")], recipient, device_branch=BRANCH)
        second = BatchBuilder(SECRET).build([outbox_item("hmac:two")], recipient, device_branch=BRANCH)
        self.assertNotEqual(first.batch_id, second.batch_id)
        with tempfile.TemporaryDirectory() as directory:
            connection = open_state_database(str(Path(directory) / "state.db"))
            store = BatchStore(connection)
            store.persist(first)
            forged = first.__class__(
                **{
                    **first.__dict__,
                    "payload_hash": second.payload_hash,
                    "ciphertext_hash": second.ciphertext_hash,
                }
            )
            with self.assertRaises((BatchConflict, ValueError)):
                store.persist(forged)
            connection.close()

    def test_flush_failure_preserves_outbox_and_retry_reuses_ciphertext(self):
        private, recipient = AnalysisPrivateKey.generate("key-1")
        transport = FakeTransport()
        transport.failures.append(TransportError("github_network_error"))
        with tempfile.TemporaryDirectory() as directory:
            connection = open_state_database(str(Path(directory) / "state.db"))
            item = outbox_item("hmac:flush")
            connection.execute(
                """INSERT INTO event_outbox (
                    event_id,event_version,revision_hash,payload_json,payload_hash,
                    state,attempt_count,next_attempt_at,last_error_code,created_at,updated_at
                ) VALUES (?,?,?,?,?,'pending',0,NULL,NULL,?,?)""",
                (
                    item.event_id, item.event_version, item.revision_hash,
                    item.payload_json, item.payload_hash,
                    "2026-08-20T00:00:00+00:00", "2026-08-20T00:00:00+00:00",
                ),
            )
            runner = BatchFlushRunner(
                connection,
                transport,
                BatchBuilder(SECRET),
                recipient,
                device_branch=BRANCH,
            )
            failed = runner.flush()
            self.assertEqual(failed.retry_batches, 1)
            self.assertEqual(connection.execute("SELECT state FROM event_outbox").fetchone()[0], "pending")
            first_batch_id = transport.calls[0].batch_id
            first_ciphertext = transport.calls[0].payload_envelope
            succeeded = runner.flush()
            self.assertEqual(succeeded.sent_batches, 1)
            self.assertEqual(transport.calls[1].batch_id, first_batch_id)
            self.assertEqual(transport.calls[1].payload_envelope, first_ciphertext)
            self.assertEqual(connection.execute("SELECT state FROM event_outbox").fetchone()[0], "sent")
            connection.close()

    def test_flush_failure_does_not_change_source_cursor(self):
        private, recipient = AnalysisPrivateKey.generate("key-1")
        transport = FakeTransport()
        transport.failures.append(TransportError("github_network_error"))
        with tempfile.TemporaryDirectory() as directory:
            connection = open_state_database(str(Path(directory) / "state.db"))
            connection.execute(
                """INSERT INTO source_cursor (
                    cursor_key, provider, source_key, source_generation,
                    fingerprint_digest, position_json, updated_at
                ) VALUES ('cursor:test','pi','hmac:source','hmac:g','digest','{"offset":7}',?)""",
                ("2026-08-20T00:00:00+00:00",),
            )
            item = outbox_item("hmac:cursor-independent")
            connection.execute(
                """INSERT INTO event_outbox (
                    event_id,event_version,revision_hash,payload_json,payload_hash,
                    state,attempt_count,next_attempt_at,last_error_code,created_at,updated_at
                ) VALUES (?,?,?,?,?,'pending',0,NULL,NULL,?,?)""",
                (
                    item.event_id, item.event_version, item.revision_hash,
                    item.payload_json, item.payload_hash,
                    "2026-08-20T00:00:00+00:00", "2026-08-20T00:00:00+00:00",
                ),
            )
            before = connection.execute(
                "SELECT position_json, updated_at FROM source_cursor WHERE cursor_key='cursor:test'"
            ).fetchone()
            runner = BatchFlushRunner(
                connection, transport, BatchBuilder(SECRET), recipient, device_branch=BRANCH
            )
            runner.flush()
            after = connection.execute(
                "SELECT position_json, updated_at FROM source_cursor WHERE cursor_key='cursor:test'"
            ).fetchone()
            self.assertEqual(tuple(before), tuple(after))
            connection.close()

    def test_retry_limit_moves_batch_and_outbox_to_dead_letter(self):
        private, recipient = AnalysisPrivateKey.generate("key-1")
        transport = FakeTransport()
        transport.failures.extend(
            [TransportError("github_network_error") for _ in range(2)]
        )
        with tempfile.TemporaryDirectory() as directory:
            connection = open_state_database(str(Path(directory) / "state.db"))
            item = outbox_item("hmac:dead-letter")
            connection.execute(
                """INSERT INTO event_outbox (
                    event_id,event_version,revision_hash,payload_json,payload_hash,
                    state,attempt_count,next_attempt_at,last_error_code,created_at,updated_at
                ) VALUES (?,?,?,?,?,'pending',0,NULL,NULL,?,?)""",
                (
                    item.event_id, item.event_version, item.revision_hash,
                    item.payload_json, item.payload_hash,
                    "2026-08-20T00:00:00+00:00", "2026-08-20T00:00:00+00:00",
                ),
            )
            runner = BatchFlushRunner(
                connection,
                transport,
                BatchBuilder(SECRET),
                recipient,
                device_branch=BRANCH,
                max_attempts=2,
            )
            self.assertEqual(runner.flush().retry_batches, 1)
            self.assertEqual(runner.flush().dead_letter_batches, 1)
            self.assertEqual(
                connection.execute("SELECT state FROM event_outbox").fetchone()[0],
                "dead_letter",
            )
            connection.close()

    def test_github_preflight_requires_private_data_repository(self):
        public_api = FakeGitHubApi(private=False)
        config = GitHubTransportConfig(
            repository="org/data-events",
            data_repository=True,
            code_repository="org/code",
        )
        transport = GitHubTransport(
            public_api, config, device_key="hmac:device", branch_secret=SECRET
        )
        with self.assertRaises(RepositoryRejected):
            transport.preflight()
        self.assertTrue(transport.device_branch.startswith("device-"))
        self.assertNotIn("hmac:device", transport.device_branch)

    def test_github_push_is_idempotent_and_remote_files_are_decryptable(self):
        private, recipient = AnalysisPrivateKey.generate("key-1")
        api = FakeGitHubApi()
        config = GitHubTransportConfig(
            repository="org/data-events",
            data_repository=True,
            code_repository="org/code",
        )
        transport = GitHubTransport(
            api, config, device_key="hmac:device", branch_secret=SECRET
        )
        item = outbox_item("hmac:remote")
        batch = BatchBuilder(SECRET).build([item], recipient, device_branch=transport.device_branch)
        with tempfile.TemporaryDirectory() as directory:
            connection = open_state_database(str(Path(directory) / "state.db"))
            ledger = BatchStore(connection).persist(batch)
            first = transport.push(ledger)
            second = transport.push(ledger)
            self.assertFalse(first.idempotent)
            self.assertTrue(second.idempotent)
            self.assertEqual(api.last_message, "encrypted batch")
            remote = transport.download(batch.batch_id)
            events = decrypt_remote_batch(remote, private)
            self.assertTrue(events[0]["event_id"].startswith("hmac:"))
            connection.close()

    def test_github_branch_hash_conflict_is_not_silently_overwritten(self):
        private, recipient = AnalysisPrivateKey.generate("key-1")
        api = FakeGitHubApi()
        config = GitHubTransportConfig(repository="org/data-events", data_repository=True)
        transport = GitHubTransport(api, config, device_key="hmac:device", branch_secret=SECRET)
        first = BatchBuilder(SECRET).build([outbox_item("hmac:conflict")], recipient, device_branch=transport.device_branch)
        connection = open_state_database(":memory:")
        ledger = BatchStore(connection).persist(first)
        transport.push(ledger)
        path = "batches/" + first.batch_id + ".enc"
        api.files[(transport.device_branch, path)] = b"different-ciphertext"
        with self.assertRaises(TransportConflict):
            transport.push(ledger)
        connection.close()

    def test_github_push_rejects_ledger_from_another_device_before_api_write(self):
        private, recipient = AnalysisPrivateKey.generate("key-cross-device")
        api = FakeGitHubApi()
        config = GitHubTransportConfig(repository="org/data-events", data_repository=True)
        transport = GitHubTransport(
            api, config, device_key="hmac:device-a", branch_secret=SECRET
        )
        other_branch = opaque_device_branch(SECRET, "hmac:device-b")
        batch = BatchBuilder(SECRET).build(
            [outbox_item("hmac:cross-device")], recipient, device_branch=other_branch
        )
        connection = open_state_database(":memory:")
        ledger = BatchStore(connection).persist(batch)
        with self.assertRaises(RepositoryRejected):
            transport.push(ledger)
        self.assertEqual(api.commits, 0)
        self.assertEqual(api.files, {})
        connection.close()

    def test_batch_builder_rejects_non_opaque_branch(self):
        _private, recipient = AnalysisPrivateKey.generate("key-branch")
        with self.assertRaises(BatchError):
            BatchBuilder(SECRET).build(
                [outbox_item("hmac:branch")], recipient, device_branch="device-hostname"
            )

    def test_corrupt_local_ledger_fails_closed(self):
        _private, recipient = AnalysisPrivateKey.generate("key-corrupt")
        batch = BatchBuilder(SECRET).build(
            [outbox_item("hmac:corrupt")], recipient, device_branch=BRANCH
        )
        connection = open_state_database(":memory:")
        store = BatchStore(connection)
        store.persist(batch)
        connection.execute(
            "UPDATE transport_batch SET payload_envelope=? WHERE batch_id=?",
            (b"corrupt", batch.batch_id),
        )
        with self.assertRaises(BatchError):
            store.get(batch.batch_id)
        connection.close()

    def test_claim_lease_prevents_duplicate_sender_and_late_receipt_is_idempotent(self):
        _private, recipient = AnalysisPrivateKey.generate("key-claim")
        batch = BatchBuilder(SECRET).build(
            [outbox_item("hmac:claim")], recipient, device_branch=BRANCH
        )
        connection = open_state_database(":memory:")
        store = BatchStore(connection)
        store.persist(batch)
        first = store.claim(batch.batch_id, "flush:first", lease_seconds=60)
        self.assertIsNotNone(first)
        self.assertIsNone(store.claim(batch.batch_id, "flush:second", lease_seconds=60))
        store.mark_sent(
            batch.batch_id,
            repository="org/data-events",
            branch=BRANCH,
            payload_hash=batch.payload_hash,
            ciphertext_hash=batch.ciphertext_hash,
            manifest_hash=batch.manifest_hash,
            owner="flush:first",
            claim_revision=first.claim_revision,
        )
        store.mark_sent(
            batch.batch_id,
            repository="org/data-events",
            branch=BRANCH,
            payload_hash=batch.payload_hash,
            ciphertext_hash=batch.ciphertext_hash,
            manifest_hash=batch.manifest_hash,
            owner="flush:first",
            claim_revision=first.claim_revision,
        )
        self.assertEqual(store.get(batch.batch_id).state, "sent")
        connection.close()

    def test_oversized_event_does_not_dead_letter_valid_sibling(self):
        _private, recipient = AnalysisPrivateKey.generate("key-size-isolation")
        valid = outbox_item("hmac:valid-sibling")
        oversized_payload = json.loads(valid.payload_json)
        oversized_payload["attributes"]["bounded_bucket"] = "x" * (300 * 1024)
        oversized_text = json.dumps(oversized_payload, sort_keys=True, separators=(",", ":"))
        oversized = dataclasses.replace(
            outbox_item("hmac:oversized-sibling"),
            payload_json=oversized_text,
            payload_hash=hashlib.sha256(oversized_text.encode()).hexdigest(),
        )
        with tempfile.TemporaryDirectory() as directory:
            connection = open_state_database(str(Path(directory) / "state.db"))
            for item in (valid, oversized):
                connection.execute(
                    """INSERT INTO event_outbox (
                        event_id,event_version,revision_hash,payload_json,payload_hash,
                        state,attempt_count,next_attempt_at,last_error_code,created_at,updated_at
                    ) VALUES (?,?,?,?,?,'pending',0,NULL,NULL,?,?)""",
                    (
                        item.event_id, item.event_version, item.revision_hash,
                        item.payload_json, item.payload_hash,
                        "2026-08-20T00:00:00+00:00", "2026-08-20T00:00:00+00:00",
                    ),
                )
            runner = BatchFlushRunner(
                connection,
                FakeTransport(),
                BatchBuilder(SECRET),
                recipient,
                device_branch=BRANCH,
                max_events_per_batch=2,
            )
            runner.flush()
            runner.flush()
            states = {
                row[0]: row[1]
                for row in connection.execute(
                    "SELECT event_id, state FROM event_outbox"
                ).fetchall()
            }
            self.assertEqual(states[valid.event_id], "sent")
            self.assertEqual(states[oversized.event_id], "dead_letter")
            connection.close()

    def test_malformed_event_does_not_dead_letter_valid_sibling(self):
        _private, recipient = AnalysisPrivateKey.generate("key-malformed-isolation")
        valid = outbox_item("hmac:valid-malformed-sibling")
        malformed = dataclasses.replace(
            outbox_item("hmac:malformed-sibling"),
            payload_json=valid.payload_json.replace("safe_bucket", "content"),
        )
        malformed = dataclasses.replace(
            malformed,
            payload_hash=hashlib.sha256(malformed.payload_json.encode()).hexdigest(),
        )
        with tempfile.TemporaryDirectory() as directory:
            connection = open_state_database(str(Path(directory) / "state.db"))
            for item in (valid, malformed):
                connection.execute(
                    """INSERT INTO event_outbox (
                        event_id,event_version,revision_hash,payload_json,payload_hash,
                        state,attempt_count,next_attempt_at,last_error_code,created_at,updated_at
                    ) VALUES (?,?,?,?,?,'pending',0,NULL,NULL,?,?)""",
                    (
                        item.event_id, item.event_version, item.revision_hash,
                        item.payload_json, item.payload_hash,
                        "2026-08-20T00:00:00+00:00", "2026-08-20T00:00:00+00:00",
                    ),
                )
            runner = BatchFlushRunner(
                connection,
                FakeTransport(),
                BatchBuilder(SECRET),
                recipient,
                device_branch=BRANCH,
                max_events_per_batch=2,
            )
            runner.flush()
            runner.flush()
            states = {
                row[0]: row[1]
                for row in connection.execute(
                    "SELECT event_id, state FROM event_outbox"
                ).fetchall()
            }
            self.assertEqual(states[valid.event_id], "sent")
            self.assertEqual(states[malformed.event_id], "dead_letter")
            connection.close()

    def test_branch_derivation_is_stable_and_opaque(self):
        first = opaque_device_branch(SECRET, "hmac:device-a")
        second = opaque_device_branch(SECRET, "hmac:device-a")
        other = opaque_device_branch(SECRET, "hmac:device-b")
        self.assertEqual(first, second)
        self.assertNotEqual(first, other)
        self.assertNotIn("device-a", first)


if __name__ == "__main__":
    unittest.main()
