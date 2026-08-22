import dataclasses
import hashlib
import tempfile
import unittest
from datetime import datetime, timezone
from typing import Optional

from src.collector import (
    BatchContractError,
    CollectionOptions,
    CollectorRuntime,
    SourceBatch,
    derive_cursor_key,
)
from src.collector.diagnostics import ParseDiagnostic
from src.collector.privacy import PrivacyProjector, PrivacyViolation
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


def _projection() -> ModelProjectionVersions:
    return ModelProjectionVersions(
        source_model_version="fake_jsonl_v1",
        canonical_schema_version="raw_event_v1",
        privacy_policy_version="fake-v1",
        storage_schema_version="storage_event_v1",
        analytical_projection_version="usage_fact_v1",
        registry_revision="registry-test-1",
    )


def _selection():
    rule = {
        "model_id": "fake_jsonl_v1",
        "tool": "fake",
        "source_kind": "jsonl",
        "status": "active",
        "priority": 10,
        "match": {"all": [{"field": "event_type", "type": "string"}]},
        "projection": dataclasses.asdict(_projection()),
    }
    registry = ModelRegistry.from_mapping(
        {"registry_revision": "registry-test-1", "models": [rule]}
    )
    fingerprint = build_fingerprint("fake", "jsonl", {"event_type": "string"})
    return fingerprint, ModelSelector(registry).select(fingerprint)


def _event(event_id: str, *, unknown_field: bool = False) -> RawAttributeEvent:
    timestamp = datetime(2026, 8, 20, tzinfo=timezone.utc)
    attributes = {
        "model_name": "safe-model",
        "session_id": "session-secret",
        "prompt": "prompt-canary",
    }
    if unknown_field:
        attributes["not_in_catalog"] = "unknown-canary"
    return RawAttributeEvent(
        event_id="hmac:" + hashlib.sha256(event_id.encode()).hexdigest(),
        event_version=1,
        revision_hash=hashlib.sha256(("revision-" + event_id).encode()).hexdigest(),
        event_type="model_usage",
        event_time=timestamp,
        observed_at=timestamp,
        device_id="device-hmac",
        provider="fake",
        client="fake-cli",
        source=SourceReference(
            source_kind="jsonl",
            source_key="opaque-source",
            source_generation=GENERATION_1,
            local_locator="/private/source/secret.jsonl",
            fingerprint="raw-fingerprint-secret",
        ),
        observation_mode="delta",
        parser_version="fake-parser-1",
        model_versions=_projection(),
        model_name="safe-model",
        usage=TokenUsage(input_tokens=3, output_tokens=2),
        attributes=attributes,
    )


class FakeAdapter:
    name = "fake"

    def __init__(self, events, *, fail_on_read: bool = False):
        self.events = tuple(events)
        self.fail_on_read = fail_on_read
        self.seen_allow_fallback = []
        self.source = SourceReference(
            source_kind="jsonl",
            source_key="opaque-source",
            source_generation=GENERATION_1,
        )
        self.fingerprint, self.selection = _selection()
        self.seen_cursors = []

    def discover_sources(self):
        return (self.source,)

    def fingerprint_source(self, source):
        return self.fingerprint

    def select_model(self, fingerprint, *, allow_fallback: bool = False):
        self.seen_allow_fallback.append(allow_fallback)
        return self.selection

    def read_incremental(self, source, cursor: Optional[object], selection):
        if self.fail_on_read:
            raise RuntimeError("source content must not be logged")
        self.seen_cursors.append(cursor)
        return SourceBatch(
            provider=self.name,
            source=source,
            fingerprint=self.fingerprint,
            selection=selection,
            events=self.events,
            next_position={"offset": len(self.events)},
        )


class EmptyAdapter(FakeAdapter):
    def discover_sources(self):
        return ()


class MismatchedBatchAdapter(FakeAdapter):
    def read_incremental(self, source, cursor, selection):
        batch = super().read_incremental(source, cursor, selection)
        return dataclasses.replace(batch, provider="other")


class SelectionMismatchAdapter(FakeAdapter):
    def read_incremental(self, source, cursor, selection):
        batch = super().read_incremental(source, cursor, selection)
        mismatched = dataclasses.replace(selection, model_id="other-model")
        return dataclasses.replace(batch, selection=mismatched)


class TestCollectorRuntime(unittest.TestCase):
    def setUp(self):
        self.profile = PrivacyProfile(
            tool="fake",
            policy_version="fake-v1",
            keep_fields=("model_name",),
            hmac_fields=("session_id",),
            drop_fields=("prompt",),
        )

    def runtime(self, state_path=":memory:", **kwargs):
        return CollectorRuntime(
            state_path,
            device_key="device-hmac",
            install_secret=b"collector-secret",
            privacy_profiles={"fake": self.profile},
            **kwargs,
        )

    def test_cursor_key_is_independent_of_parser_and_model_versions(self):
        first = derive_cursor_key(
            b"secret", "device", "installation", "source", "generation"
        )
        second = derive_cursor_key(
            b"secret", "device", "installation", "source", "generation"
        )
        self.assertEqual(first, second)
        self.assertNotIn("parser", first)
        self.assertNotIn("model", first)

    def test_runtime_passes_explicit_fallback_policy_to_adapter(self):
        adapter = FakeAdapter((_event("fallback-policy"),))
        with self.runtime(
            options=CollectionOptions(allow_fallback=True)
        ) as runtime:
            runtime.collect_adapter(adapter)
        self.assertEqual(adapter.seen_allow_fallback, [True])

    def test_diagnostic_detail_is_bounded_and_content_free(self):
        diagnostic = ParseDiagnostic(
            provider="fake",
            code="provider_error",
            detail="x" * 200,
        )
        self.assertEqual(len(diagnostic.safe_detail), 80)
        self.assertEqual(diagnostic.detail, diagnostic.safe_detail)
        canary = ParseDiagnostic(
            provider="fake",
            code="provider_error",
            detail="prompt-canary /private/secret.txt",
        )
        self.assertEqual(canary.safe_detail, "redacted")
        self.assertEqual(canary.detail, "redacted")

    def test_privacy_projector_rejects_unknown_fields_in_strict_mode(self):
        projector = PrivacyProjector(b"secret")
        with self.assertRaises(PrivacyViolation):
            projector.project_attributes(
                {"not_in_catalog": "canary"},
                self.profile,
            )

    def test_collection_commits_safe_outbox_before_cursor(self):
        adapter = FakeAdapter((_event("one"),))
        with self.runtime() as runtime:
            summary = runtime.collect_adapter(adapter)
            self.assertEqual(summary.accepted_events, 1)
            self.assertEqual(runtime.outbox_store.pending_count(), 1)
            cursor = runtime.cursor_store.get(
                derive_cursor_key(
                    b"collector-secret",
                    "device-hmac",
                    None,
                    "opaque-source",
                    GENERATION_1,
                )
            )
            self.assertIsNotNone(cursor)
            payload = runtime.outbox_store.pending()[0].payload_json
            self.assertIn("safe-model", payload)
            self.assertNotIn("prompt-canary", payload)
            self.assertNotIn("session-secret", payload)
            self.assertNotIn("/private/source", payload)
            self.assertNotIn("raw-fingerprint-secret", payload)
            self.assertIn("hmac:", payload)

    def test_top_level_identity_must_be_hmac_projected(self):
        event = dataclasses.replace(_event("raw-identity"), session_key="raw-session")
        adapter = FakeAdapter((event,))
        with self.runtime() as runtime:
            summary = runtime.collect_adapter(adapter)
            self.assertEqual(summary.rejected_events, 1)
            self.assertEqual(
                runtime.recent_runs()[0].diagnostic_codes,
                ("privacy_rejected",),
            )
            self.assertEqual(runtime.outbox_store.pending_count(), 0)

    def test_profile_can_drop_structural_tool_events(self):
        event = dataclasses.replace(
            _event("tool-event"),
            tool_events=(
                {"position": 0, "tool_class": "shell", "tool_name": "internal"},
            ),
        )
        adapter = FakeAdapter((event,))
        with self.runtime() as runtime:
            summary = runtime.collect_adapter(adapter)
            self.assertEqual(summary.accepted_events, 1)
            payload = runtime.outbox_store.pending()[0].payload_json
            self.assertIn('"tool_events":[]', payload)

    def test_outbox_attempt_ledger_is_content_free_and_stateful(self):
        adapter = FakeAdapter((_event("attempt"),))
        with self.runtime() as runtime:
            runtime.collect_adapter(adapter)
            item = runtime.outbox_store.pending()[0]
            runtime.outbox_store.mark_retry(item, "network_unavailable")
            retry = runtime.outbox_store.pending()[0]
            self.assertEqual(retry.state, "retry")
            self.assertEqual(retry.attempt_count, 1)
            self.assertEqual(retry.last_error_code, "network_unavailable")
            runtime.outbox_store.mark_sent(retry)
            self.assertEqual(runtime.outbox_store.pending_count(), 0)

    def test_repeated_scan_is_idempotent_and_reuses_cursor(self):
        adapter = FakeAdapter((_event("one"),))
        with self.runtime() as runtime:
            runtime.collect_adapter(adapter)
            runtime.collect_adapter(adapter)
            self.assertEqual(runtime.outbox_store.pending_count(), 1)
            self.assertEqual(len(adapter.seen_cursors), 2)
            self.assertIsNone(adapter.seen_cursors[0])
            self.assertIsNotNone(adapter.seen_cursors[1])

    def test_cursor_scope_includes_tool_installation_key(self):
        adapter = FakeAdapter((_event("installation"),))
        with self.runtime(tool_installation_key="installation-a") as runtime:
            runtime.collect_adapter(adapter)
            scoped_key = derive_cursor_key(
                b"collector-secret",
                "device-hmac",
                "installation-a",
                "opaque-source",
                GENERATION_1,
            )
            unscoped_key = derive_cursor_key(
                b"collector-secret",
                "device-hmac",
                None,
                "opaque-source",
                GENERATION_1,
            )
            self.assertIsNotNone(runtime.cursor_store.get(scoped_key))
            self.assertIsNone(runtime.cursor_store.get(unscoped_key))

    def test_source_generation_creates_a_new_cursor_namespace(self):
        first = derive_cursor_key(
            b"collector-secret", "device", "installation", "source", GENERATION_1
        )
        second = derive_cursor_key(
            b"collector-secret", "device", "installation", "source", GENERATION_2
        )
        self.assertNotEqual(first, second)

    def test_state_survives_runtime_restart(self):
        adapter = FakeAdapter((_event("persisted"),))
        with tempfile.TemporaryDirectory() as directory:
            with self.runtime(state_path=directory + "/state.db") as runtime:
                runtime.collect_adapter(adapter)
            with self.runtime(state_path=directory + "/state.db") as reopened:
                self.assertEqual(reopened.outbox_store.pending_count(), 1)
                self.assertEqual(len(reopened.recent_runs()), 1)

    def test_empty_source_is_recorded_without_advancing_any_cursor(self):
        adapter = EmptyAdapter(())
        with self.runtime() as runtime:
            summary = runtime.collect_adapter(adapter)
            self.assertEqual(summary.error_count, 1)
            self.assertEqual(runtime.outbox_store.pending_count(), 0)
            self.assertEqual(runtime.recent_runs()[0].diagnostic_codes, ("empty_source",))

    def test_runtime_quarantines_a_mismatched_batch_contract(self):
        adapter = MismatchedBatchAdapter((_event("mismatch"),))
        with self.runtime() as runtime:
            summary = runtime.collect_adapter(adapter)
            self.assertEqual(summary.error_count, 1)
            self.assertEqual(runtime.outbox_store.pending_count(), 0)

    def test_runtime_quarantines_a_mismatched_selection(self):
        adapter = SelectionMismatchAdapter((_event("selection-mismatch"),))
        with self.runtime() as runtime:
            summary = runtime.collect_adapter(adapter)
            self.assertEqual(summary.error_count, 1)
            self.assertEqual(summary.diagnostic_codes, ("batch_contract_mismatch",))
            self.assertEqual(runtime.outbox_store.pending_count(), 0)

    def test_nested_content_canary_is_rejected_before_outbox(self):
        profile = PrivacyProfile(
            tool="fake",
            policy_version="fake-v2",
            keep_fields=("usage",),
        )
        projector = PrivacyProjector(b"secret")
        with self.assertRaises(PrivacyViolation):
            projector.project_attributes(
                {"usage": {"input_tokens": 3, "prompt": "canary"}},
                profile,
            )

    def test_privacy_rejection_is_quarantined_and_advances_cursor(self):
        adapter = FakeAdapter((_event("rejected", unknown_field=True),))
        with self.runtime() as runtime:
            summary = runtime.collect_adapter(adapter)
            self.assertEqual(summary.rejected_events, 1)
            self.assertEqual(runtime.outbox_store.pending_count(), 0)
            key = derive_cursor_key(
                b"collector-secret",
                "device-hmac",
                None,
                "opaque-source",
                GENERATION_1,
            )
            cursor = runtime.cursor_store.get(key)
            self.assertIsNotNone(cursor)
            self.assertEqual(cursor.position, {"offset": 1})
            self.assertEqual(runtime.quarantine_store.count("open"), 1)

    def test_cursor_and_outbox_rollback_together_on_cursor_failure(self):
        adapter = FakeAdapter((_event("rollback"),))
        with self.runtime() as runtime:
            original_save = runtime.cursor_store.save

            def fail_save(cursor):
                raise RuntimeError("cursor failure")

            runtime.cursor_store.save = fail_save
            summary = runtime.collect_adapter(adapter)
            runtime.cursor_store.save = original_save
            self.assertEqual(summary.error_count, 1)
            self.assertEqual(
                runtime.recent_runs()[0].diagnostic_codes,
                ("cursor_commit_failed",),
            )
            self.assertEqual(runtime.outbox_store.pending_count(), 0)
            self.assertIsNone(
                runtime.cursor_store.get(
                    derive_cursor_key(
                        b"collector-secret",
                        "device-hmac",
                        None,
                        "opaque-source",
                        GENERATION_1,
                    )
                )
            )

    def test_outbox_commit_failure_does_not_advance_cursor(self):
        adapter = FakeAdapter((_event("outbox-rollback"),))
        with self.runtime() as runtime:
            original_enqueue = runtime.outbox_store.enqueue_many

            def fail_enqueue(events, privacy_by_event=None):
                raise RuntimeError("outbox failure")

            runtime.outbox_store.enqueue_many = fail_enqueue
            summary = runtime.collect_adapter(adapter)
            runtime.outbox_store.enqueue_many = original_enqueue
            self.assertEqual(summary.error_count, 1)
            self.assertEqual(
                runtime.recent_runs()[0].diagnostic_codes,
                ("outbox_commit_failed",),
            )
            self.assertEqual(runtime.outbox_store.pending_count(), 0)
            key = derive_cursor_key(
                b"collector-secret",
                "device-hmac",
                None,
                "opaque-source",
                        GENERATION_1,
            )
            self.assertIsNone(runtime.cursor_store.get(key))

    def test_collection_run_source_key_is_opaque(self):
        adapter = FakeAdapter((_event("opaque-source-key"),))
        with self.runtime() as runtime:
            runtime.collect_adapter(adapter)
            stored = runtime.recent_runs()[0].source_key
            self.assertTrue(stored.startswith("hmac:"))
            self.assertNotIn("opaque-source", stored)

    def test_provider_failure_does_not_clear_other_provider_state(self):
        good = FakeAdapter((_event("good"),))
        bad = FakeAdapter((), fail_on_read=True)
        with self.runtime() as runtime:
            summaries = runtime.collect_all((bad, good))
            self.assertEqual(summaries[0].error_count, 1)
            self.assertEqual(summaries[1].accepted_events, 1)
            self.assertEqual(runtime.outbox_store.pending_count(), 1)

    def test_unknown_model_selection_isolated_without_cursor(self):
        adapter = FakeAdapter((_event("unknown"),))
        adapter.selection = dataclasses.replace(
            adapter.selection,
            status="unknown",
            model_id=None,
            source_fingerprint_digest=adapter.fingerprint.digest,
        )
        with self.runtime() as runtime:
            summary = runtime.collect_adapter(adapter)
            self.assertEqual(summary.accepted_events, 0)
            self.assertEqual(summary.error_count, 1)
            self.assertEqual(runtime.outbox_store.pending_count(), 0)
            self.assertEqual(runtime.recent_runs()[0].diagnostic_codes, ("model_unknown",))


if __name__ == "__main__":
    unittest.main()
