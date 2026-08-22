import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.collector import CollectorRuntime, derive_cursor_key
from src.collector.adapters.agy import AgyAdapter, AgyAdapterConfig
from src.collector.adapters.agy_account import AccountResolution
from src.collector.adapters.agy_account import AgyAccountTimeline
from src.models.privacy.agy import default_profile

from tests.fixtures.collector.agy.synthetic import append_step, create_database


class TestAgyAdapter(unittest.TestCase):
    def config(self, root, device="device-a", install=b"install-a"):
        return AgyAdapterConfig(
            database_root=root,
            device_key=device,
            install_secret=install,
            gemini_root=root,
            max_steps=100,
            probe_rows=16,
        )

    def adapter(self, root, device="device-a", install=b"install-a", account=None):
        resolver = None
        if account is not None:
            resolver = lambda _event_time: AccountResolution(account, "fixture")
        return AgyAdapter(
            self.config(root, device=device, install=install),
            account_resolver=resolver,
        )

    def runtime(self, device="device-a", install=b"install-a", account=b"account"):
        return CollectorRuntime(
            ":memory:",
            device_key=device,
            install_secret=install,
            account_secret=account,
            privacy_profiles={"agy": default_profile()},
        )

    def test_fingerprint_selects_strict_agy_model_without_payload_values(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            create_database(root / "fixture.db")
            adapter = self.adapter(root)
            source = adapter.discover_sources()[0]
            fingerprint = adapter.fingerprint_source(source)
            selection = adapter.select_model(fingerprint)
            self.assertEqual(selection.status, "matched")
            self.assertEqual(selection.model_id, "agy_sqlite_conversation_v1")
            self.assertEqual(
                fingerprint.database_schema_digest,
                "5adfdfaf6f5fe2c2af76a08af1fe1b42d99c90923b0a725a985608ae651cb235",
            )
            self.assertNotIn("fixture", repr(fingerprint))

    def test_runtime_reads_incrementally_and_reuses_event_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = create_database(root / "fixture.db", rows=2)
            adapter = self.adapter(root, account="account@example.invalid")
            with self.runtime() as runtime:
                first = runtime.collect_adapter(adapter)
                self.assertEqual(first.accepted_events, 2)
                first_items = runtime.outbox_store.pending()
                first_ids = {item.event_id for item in first_items}
                source = adapter.discover_sources()[0]
                cursor_key = derive_cursor_key(
                    b"install-a",
                    "device-a",
                    None,
                    source.source_key,
                    source.source_generation,
                )
                cursor = runtime.cursor_store.get(cursor_key)
                self.assertEqual(cursor.position, {"last_step_idx": 1})

                with sqlite3.connect(path) as connection:
                    append_step(connection, 2, input_tokens=12, output_tokens=5)
                    connection.commit()

                second = runtime.collect_adapter(adapter)
                self.assertEqual(second.accepted_events, 1)
                self.assertEqual(runtime.outbox_store.pending_count(), 3)
                second_ids = {
                    item.event_id for item in runtime.outbox_store.pending()
                }
                self.assertEqual(len(first_ids & second_ids), 2)

                repeated = runtime.collect_adapter(adapter)
                self.assertEqual(repeated.accepted_events, 0)
                self.assertEqual(runtime.outbox_store.pending_count(), 3)

    def test_malformed_record_is_diagnosed_and_cursor_can_advance(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = create_database(root / "fixture.db", rows=1)
            with sqlite3.connect(path) as connection:
                append_step(connection, 1, malformed=True)
                connection.commit()
            adapter = self.adapter(root)
            with self.runtime() as runtime:
                summary = runtime.collect_adapter(adapter)
                self.assertEqual(summary.accepted_events, 1)
                self.assertIn("partial_parse", summary.diagnostic_codes)
                self.assertEqual(runtime.outbox_store.pending_count(), 1)

    def test_empty_database_has_explicit_diagnostic(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            create_database(root / "empty.db", rows=0)
            adapter = self.adapter(root)
            with self.runtime() as runtime:
                summary = runtime.collect_adapter(adapter)
                self.assertEqual(summary.accepted_events, 0)
                self.assertIn("empty_source", summary.diagnostic_codes)
                self.assertEqual(runtime.outbox_store.pending_count(), 0)

    def test_uninstalled_and_non_directory_sources_have_distinct_diagnostics(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            missing = root / "missing"
            missing_adapter = self.adapter(missing)
            with self.runtime() as runtime:
                missing_summary = runtime.collect_adapter(missing_adapter)
                self.assertEqual(missing_summary.diagnostic_codes, ("not_installed",))
            file_root = root / "not-a-directory"
            file_root.write_text("fixture")
            file_adapter = self.adapter(file_root)
            with self.runtime() as runtime:
                file_summary = runtime.collect_adapter(file_adapter)
                self.assertEqual(
                    file_summary.diagnostic_codes,
                    ("permission_denied",),
                )

    def test_schema_drift_isolated_without_cursor_or_outbox(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = create_database(root / "drift.db")
            with sqlite3.connect(path) as connection:
                connection.execute("ALTER TABLE steps ADD COLUMN drift_payload TEXT")
                connection.commit()
            adapter = self.adapter(root)
            with self.runtime() as runtime:
                summary = runtime.collect_adapter(adapter)
                self.assertEqual(summary.accepted_events, 0)
                self.assertIn("model_incompatible", summary.diagnostic_codes)
                self.assertEqual(runtime.outbox_store.pending_count(), 0)
                self.assertEqual(
                    runtime.connection.execute("SELECT COUNT(*) FROM source_cursor").fetchone()[0],
                    0,
                )

    def test_raw_context_and_account_identity_never_enter_outbox(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            create_database(root / "privacy.db", rows=1)
            adapter = self.adapter(root, account="account@example.invalid")
            with self.runtime() as runtime:
                runtime.collect_adapter(adapter)
                payload = json.loads(runtime.outbox_store.pending()[0].payload_json)
                encoded = json.dumps(payload, sort_keys=True)
                self.assertNotIn("account@example.invalid", encoded)
                self.assertNotIn("file:///fixture/workspace", encoded)
                self.assertNotIn("fixture-agent", encoded)
                self.assertTrue(payload["account_key"].startswith("hmac:"))
                self.assertTrue(payload["session_key"].startswith("hmac:"))
                self.assertTrue(payload["binding_key"].startswith("hmac:"))

    def test_missing_account_secret_keeps_account_unknown(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            create_database(root / "unknown-account.db", rows=1)
            adapter = self.adapter(root, account="account@example.invalid")
            with CollectorRuntime(
                ":memory:",
                device_key="device-a",
                install_secret=b"install-a",
                privacy_profiles={"agy": default_profile()},
            ) as runtime:
                runtime.collect_adapter(adapter)
                payload = json.loads(runtime.outbox_store.pending()[0].payload_json)
                self.assertEqual(payload["account_key"], "unknown")
                self.assertNotIn("account@example.invalid", json.dumps(payload))

    def test_read_only_adapter_does_not_mutate_database_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = create_database(root / "readonly.db", rows=1)
            before = path.read_bytes()
            adapter = self.adapter(root)
            source = adapter.discover_sources()[0]
            fingerprint = adapter.fingerprint_source(source)
            selection = adapter.select_model(fingerprint)
            adapter.read_incremental(source, None, selection)
            self.assertEqual(path.read_bytes(), before)

    def test_same_account_hmac_links_two_devices(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            root_a = root / "a"
            root_b = root / "b"
            root_a.mkdir()
            root_b.mkdir()
            create_database(root_a / "a.db", rows=1)
            create_database(root_b / "b.db", rows=1)
            adapter_a = self.adapter(
                root_a,
                device="device-a",
                install=b"install-a",
                account="same@example.invalid",
            )
            adapter_b = self.adapter(
                root_b,
                device="device-b",
                install=b"install-b",
                account="same@example.invalid",
            )
            with self.runtime("device-a", b"install-a") as runtime_a:
                runtime_a.collect_adapter(adapter_a)
                payload_a = json.loads(runtime_a.outbox_store.pending()[0].payload_json)
            with self.runtime("device-b", b"install-b") as runtime_b:
                runtime_b.collect_adapter(adapter_b)
                payload_b = json.loads(runtime_b.outbox_store.pending()[0].payload_json)
            self.assertEqual(payload_a["account_key"], payload_b["account_key"])
            self.assertNotEqual(payload_a["device_key"], payload_b["device_key"])
            self.assertNotEqual(
                payload_a["tool_installation_key"],
                payload_b["tool_installation_key"],
            )

    def test_account_timeline_reads_only_expected_local_shapes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "antigravity-cli" / "log").mkdir(parents=True)
            (root / "google_accounts.json").write_text(
                json.dumps({"active": "current@example.invalid", "old": []})
            )
            (root / "antigravity-cli" / "log" / "fixture.log").write_text(
                "I0820 12:00:00.000 applyAuthResult: "
                "email=fixture@example.invalid\n"
            )
            timeline = AgyAccountTimeline.from_root(root)
            resolution = timeline.resolve(timeline.events[0][0] + timedelta(minutes=1))
            self.assertEqual(resolution.identity, "fixture@example.invalid")
            self.assertEqual(resolution.quality, "auth_log")


if __name__ == "__main__":
    unittest.main()
