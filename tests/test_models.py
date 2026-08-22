import importlib
import unittest
from dataclasses import fields
from datetime import datetime, timezone

from src.models import (
    AccountRef,
    ActivityMetrics,
    CostObservation,
    CollectionRun,
    DeviceAccountBinding,
    DeviceIdentity,
    ModelProjectionVersions,
    RawAttributeEvent,
    SourceReference,
    SourceCursor,
    ToolInstallationRef,
    TokenUsage,
    UsageFact,
)
from src.model_registry import ModelRegistry, ModelSelector, build_fingerprint
from src.models.analytical import (
    AgyUsageFact,
    ClaudeUsageFact,
    CodexUsageFact,
    OpenCodeUsageFact,
    PiUsageFact,
)
from src.models.canonical import (
    AgyCanonicalEvent,
    ClaudeCanonicalEvent,
    CodexCanonicalEvent,
    OpenCodeCanonicalEvent,
    PiCanonicalEvent,
)
from src.models.canonical.pi import PiCanonicalAttributes
from src.models.privacy import (
    AgyPrivacyModel,
    ClaudePrivacyModel,
    CodexPrivacyModel,
    OpenCodePrivacyModel,
    PiPrivacyModel,
)
from src.models.storage import (
    AgyStorageEvent,
    ClaudeStorageEvent,
    CodexStorageEvent,
    OpenCodeStorageEvent,
    PiStorageEvent,
)
from src.models.source.pi import PiSourceRecord
from src.models.source import (
    AgySourceRecord,
    ClaudeSourceRecord,
    CodexSourceRecord,
    OpenCodeSourceRecord,
)


TOOLS = ("agy", "codex", "claude", "opencode", "pi")
LAYERS = ("source", "canonical", "privacy", "storage", "analytical")


class TestLayeredModels(unittest.TestCase):
    def test_all_tool_layer_modules_import(self):
        for layer in LAYERS:
            for tool in TOOLS:
                module = importlib.import_module("src.models.%s.%s" % (layer, tool))
                self.assertIsNotNone(module)

    def test_shared_values_validate_and_preserve_missingness(self):
        usage = TokenUsage(input_tokens=10, output_tokens=None)
        self.assertEqual(usage.input_tokens, 10)
        self.assertIsNone(usage.output_tokens)
        with self.assertRaises(ValueError):
            TokenUsage(input_tokens=-1)
        with self.assertRaises(ValueError):
            ActivityMetrics(duration_ms=-1)

    def test_runtime_state_values_validate_time_and_counts(self):
        timestamp = datetime(2026, 8, 20, tzinfo=timezone.utc)
        cursor = SourceCursor(
            cursor_key="cursor:key",
            provider="fake",
            source_key="source:key",
            source_generation="generation-1",
            position={"offset": 2},
            updated_at=timestamp,
        )
        self.assertEqual(cursor.position["offset"], 2)
        run = CollectionRun(
            run_id="run:key",
            provider="fake",
            status="success",
            started_at=timestamp,
            finished_at=timestamp,
            accepted_count=2,
        )
        self.assertEqual(run.accepted_count, 2)
        with self.assertRaises(ValueError):
            CollectionRun(
                run_id="run:bad",
                provider="fake",
                status="failed",
                started_at=timestamp,
                accepted_count=-1,
            )

    def test_event_carries_independent_projection_versions(self):
        versions = ModelProjectionVersions(
            source_model_version="pi_jsonl_usage_v2",
            canonical_schema_version="raw_event_v1",
            privacy_policy_version="pi-v1",
            storage_schema_version="storage_event_v1",
            analytical_projection_version="usage_fact_v1",
            registry_revision="registry-test-1",
        )
        self.assertEqual(versions.source_model_version, "pi_jsonl_usage_v2")
        self.assertEqual(versions.registry_revision, "registry-test-1")
        with self.assertRaises(ValueError):
            ModelProjectionVersions(source_model_version="")

    def test_model_selector_uses_structure_without_tool_release_version(self):
        registry = ModelRegistry.load()
        fingerprint = build_fingerprint(
            "pi",
            "jsonl",
            {
                "entry_type": "string",
                "provider_id": "string",
                "model_id": "string",
                "api": "string",
                "usage.input": "integer",
                "timestamp": "number",
            },
            observed_values={"entry_type": ("message",)},
            timestamp_unit="unix_milliseconds",
        )
        selection = ModelSelector(registry).select(fingerprint)
        self.assertEqual(selection.status, "matched")
        self.assertEqual(selection.model_id, "pi_jsonl_usage_v2")
        self.assertEqual(selection.match_level, "field_signature")
        self.assertEqual(
            selection.model_versions.privacy_policy_version,
            "pi-v1",
        )
        self.assertEqual(selection.registry_revision, "registry-2026-08-20-3")

        unknown = build_fingerprint("pi", "jsonl", {"unknown": "object"})
        unknown_selection = ModelSelector(registry).select(unknown)
        self.assertEqual(unknown_selection.status, "unknown")
        self.assertIsNone(unknown_selection.model_id)

    def test_model_selector_rejects_ambiguous_equal_rules(self):
        base_rule = {
            "tool": "pi",
            "source_kind": "jsonl",
            "status": "active",
            "priority": 10,
            "match": {"all": [{"field": "entry_type", "type": "string"}]},
            "projection": {
                "source_model_version": "pi_v1",
                "canonical_schema_version": "raw_event_v1",
                "privacy_policy_version": "pi-v1",
                "storage_schema_version": "storage_event_v1",
                "analytical_projection_version": "usage_fact_v1",
                "registry_revision": "registry-test-1",
            },
        }
        first = dict(base_rule, model_id="pi_first")
        second = dict(base_rule, model_id="pi_second")
        registry = ModelRegistry.from_mapping(
            {"registry_revision": "registry-test-1", "models": [first, second]}
        )
        fingerprint = build_fingerprint("pi", "jsonl", {"entry_type": "string"})
        selection = ModelSelector(registry).select(fingerprint)
        self.assertEqual(selection.status, "ambiguous")
        self.assertEqual(selection.candidate_model_ids, ("pi_first", "pi_second"))

    def test_model_selector_distinguishes_incompatible_structure(self):
        registry = ModelRegistry.load()
        fingerprint = build_fingerprint(
            "pi",
            "jsonl",
            {
                "entry_type": "string",
                "provider_id": "string",
                "model_id": "string",
                "api": "string",
                "usage.input": "string",
                "timestamp": "number",
            },
            observed_values={"entry_type": ("message",)},
            timestamp_unit="unix_milliseconds",
        )
        selection = ModelSelector(registry).select(fingerprint)
        self.assertEqual(selection.status, "incompatible")
        self.assertEqual(selection.model_id, "pi_jsonl_usage_v2")
        self.assertTrue(selection.conflicting_evidence)
        self.assertTrue(
            any("usage.input" in item for item in selection.conflicting_evidence)
        )

    def test_model_selection_diagnostics_do_not_echo_observed_values(self):
        rule = {
            "model_id": "pi_enum_v1",
            "tool": "pi",
            "source_kind": "jsonl",
            "status": "active",
            "priority": 1,
            "match": {
                "all": [
                    {"field": "entry_type", "type": "string", "in": ["message"]}
                ]
            },
            "projection": {
                "source_model_version": "pi_enum_v1",
                "canonical_schema_version": "raw_event_v1",
                "privacy_policy_version": "pi-v1",
                "storage_schema_version": "storage_event_v1",
                "analytical_projection_version": "usage_fact_v1",
                "registry_revision": "registry-test-1",
            },
        }
        registry = ModelRegistry.from_mapping(
            {"registry_revision": "registry-test-1", "models": [rule]}
        )
        secret_value = "prompt-canary-should-not-leak"
        fingerprint = build_fingerprint(
            "pi",
            "jsonl",
            {"entry_type": "string"},
            observed_values={"entry_type": (secret_value,)},
        )
        selection = ModelSelector(registry).select(fingerprint)
        self.assertEqual(selection.status, "incompatible")
        evidence = " ".join(selection.conflicting_evidence)
        self.assertNotIn(secret_value, evidence)

    def test_model_selector_marks_timestamp_unit_conflict_incompatible(self):
        registry = ModelRegistry.load()
        fingerprint = build_fingerprint(
            "pi",
            "jsonl",
            {
                "entry_type": "string",
                "provider_id": "string",
                "model_id": "string",
                "api": "string",
                "usage.input": "integer",
                "timestamp": "number",
            },
            observed_values={"entry_type": ("message",)},
            timestamp_unit="unix_seconds",
        )
        selection = ModelSelector(registry).select(fingerprint)
        self.assertEqual(selection.status, "incompatible")
        self.assertTrue(any("timestamp" in item for item in selection.conflicting_evidence))

    def test_model_selector_requires_explicit_fallback(self):
        fallback_rule = {
            "model_id": "pi_safe_fallback_v1",
            "tool": "pi",
            "source_kind": "jsonl",
            "status": "active",
            "priority": 1,
            "fallback": True,
            "fallback_confidence": 0.15,
            "match": {"all": [{"field": "provider_id", "type": "string"}]},
            "projection": {
                "source_model_version": "pi_safe_fallback_v1",
                "canonical_schema_version": "raw_event_v1",
                "privacy_policy_version": "pi-v1",
                "storage_schema_version": "storage_event_v1",
                "analytical_projection_version": "usage_fact_v1",
                "registry_revision": "registry-test-1",
            },
        }
        registry = ModelRegistry.from_mapping(
            {"registry_revision": "registry-test-1", "models": [fallback_rule]}
        )
        fingerprint = build_fingerprint(
            "pi", "jsonl", {"provider_id": "string"}
        )
        selector = ModelSelector(registry)
        self.assertEqual(selector.select(fingerprint).status, "unknown")
        selection = selector.select(fingerprint, allow_fallback=True)
        self.assertEqual(selection.status, "fallback")
        self.assertEqual(selection.model_id, "pi_safe_fallback_v1")
        self.assertEqual(selection.confidence, 0.15)

    def test_model_rule_rejects_invalid_fallback_confidence(self):
        base_rule = {
            "model_id": "pi_invalid_fallback_v1",
            "tool": "pi",
            "source_kind": "jsonl",
            "status": "active",
            "fallback": True,
            "fallback_confidence": 1.1,
            "match": {"all": [{"field": "provider_id", "type": "string"}]},
            "projection": {
                "source_model_version": "pi_invalid_fallback_v1",
                "canonical_schema_version": "raw_event_v1",
                "privacy_policy_version": "pi-v1",
                "storage_schema_version": "storage_event_v1",
                "analytical_projection_version": "usage_fact_v1",
                "registry_revision": "registry-test-1",
            },
        }
        with self.assertRaises(ValueError):
            ModelRegistry.from_mapping(
                {"registry_revision": "registry-test-1", "models": [base_rule]}
            )

    def test_model_selector_keeps_missing_evidence_unknown(self):
        registry = ModelRegistry.load()
        fingerprint = build_fingerprint(
            "pi",
            "jsonl",
            {"entry_type": "string"},
            observed_values={"entry_type": ("message",)},
        )
        selection = ModelSelector(registry).select(fingerprint)
        self.assertEqual(selection.status, "unknown")
        self.assertIsNone(selection.model_id)
        self.assertTrue(selection.missing_evidence)

    def test_tool_layer_model_slugs_match_registry_projection(self):
        source_types = {
            "agy": AgySourceRecord,
            "codex": CodexSourceRecord,
            "claude": ClaudeSourceRecord,
            "opencode": OpenCodeSourceRecord,
            "pi": PiSourceRecord,
        }
        canonical_types = {
            "agy": AgyCanonicalEvent,
            "codex": CodexCanonicalEvent,
            "claude": ClaudeCanonicalEvent,
            "opencode": OpenCodeCanonicalEvent,
            "pi": PiCanonicalEvent,
        }
        privacy_types = {
            "agy": AgyPrivacyModel,
            "codex": CodexPrivacyModel,
            "claude": ClaudePrivacyModel,
            "opencode": OpenCodePrivacyModel,
            "pi": PiPrivacyModel,
        }
        storage_types = {
            "agy": AgyStorageEvent,
            "codex": CodexStorageEvent,
            "claude": ClaudeStorageEvent,
            "opencode": OpenCodeStorageEvent,
            "pi": PiStorageEvent,
        }
        analytical_types = {
            "agy": AgyUsageFact,
            "codex": CodexUsageFact,
            "claude": ClaudeUsageFact,
            "opencode": OpenCodeUsageFact,
            "pi": PiUsageFact,
        }
        registry_rules = {
            rule.tool: rule for rule in ModelRegistry.load().models
        }
        for tool, source_type in source_types.items():
            self.assertEqual(source_type.MODEL_SLUG, registry_rules[tool].model_id)
            self.assertTrue(canonical_types[tool].MODEL_SLUG.endswith("_v1"))
            self.assertTrue(privacy_types[tool].MODEL_SLUG.endswith("_v1"))
            self.assertTrue(storage_types[tool].MODEL_SLUG.endswith("_v1"))
            self.assertEqual(
                analytical_types[tool].PROJECTION_VERSION,
                registry_rules[tool].projection.analytical_projection_version,
            )

    def test_raw_attribute_event_can_be_constructed(self):
        timestamp = datetime(2026, 8, 19, tzinfo=timezone.utc)
        event = RawAttributeEvent(
            event_id="event-1",
            event_version=1,
            revision_hash="revision-1",
            event_type="model_usage",
            event_time=timestamp,
            observed_at=timestamp,
            device_id="device-1",
            provider="example",
            client="example-cli",
            source=SourceReference(source_kind="jsonl", source_key="local-file"),
            observation_mode="delta",
            parser_version="example-1",
            usage=TokenUsage(input_tokens=2, output_tokens=3),
        )
        self.assertEqual(event.usage.output_tokens, 3)
        self.assertEqual(event.source.source_kind, "jsonl")
        self.assertEqual(event.account_key, "unknown")
        self.assertEqual(event.device_key, "device-1")

    def test_device_account_relationship_is_many_to_many_and_time_bounded(self):
        first_seen = datetime(2026, 8, 19, tzinfo=timezone.utc)
        second_seen = datetime(2026, 8, 20, tzinfo=timezone.utc)
        device = DeviceIdentity(
            device_key="device-1",
            installation_key="collector-1",
            first_seen_at=first_seen,
            last_seen_at=second_seen,
        )
        account = AccountRef(
            account_key="hmac:account-a",
            account_namespace="openai",
            provider="openai",
        )
        installation = ToolInstallationRef(
            installation_key="hmac:codex-installation",
            device_key=device.device_key,
            tool="codex",
            provider="openai",
        )
        binding = DeviceAccountBinding(
            binding_key="hmac:binding-a",
            device_key=device.device_key,
            account_key=account.account_key,
            provider=account.provider,
            tool=installation.tool,
            tool_installation_key=installation.installation_key,
            valid_from=first_seen,
            valid_to=second_seen,
        )
        second_device_binding = DeviceAccountBinding(
            binding_key="hmac:binding-b",
            device_key="device-2",
            account_key=account.account_key,
            provider="openai",
            tool="codex",
            valid_from=first_seen,
        )
        self.assertEqual(binding.account_key, second_device_binding.account_key)
        self.assertNotEqual(binding.device_key, second_device_binding.device_key)
        with self.assertRaises(ValueError):
            DeviceAccountBinding(
                binding_key="hmac:invalid",
                device_key="device-1",
                account_key="unknown",
                provider="openai",
                tool="codex",
                valid_from=second_seen,
                valid_to=first_seen,
            )

    def test_canonical_events_fix_tool_identity(self):
        timestamp = datetime(2026, 8, 19, tzinfo=timezone.utc)
        common = dict(
            event_id="event-1",
            event_version=1,
            revision_hash="revision-1",
            event_type="model_usage",
            event_time=timestamp,
            observed_at=timestamp,
            device_id="device-1",
            source=SourceReference(source_kind="jsonl", source_key="local-file"),
            observation_mode="delta",
            parser_version="tool-1",
        )
        events = (
            (AgyCanonicalEvent, "agy", "antigravity-cli"),
            (CodexCanonicalEvent, "openai", "codex"),
            (ClaudeCanonicalEvent, "anthropic", "claude-code"),
            (OpenCodeCanonicalEvent, "openai-compatible", "opencode"),
            (PiCanonicalEvent, "openai-compatible", "pi"),
        )
        for event_type, provider, client in events:
            event = event_type(**common)
            self.assertEqual(event.provider, provider)
            self.assertEqual(event.client, client)
            self.assertEqual(event.account_key, "unknown")
            self.assertEqual(event.account_status, "unknown")

    def test_privacy_profiles_keep_sensitive_fields_out_of_egress(self):
        profiles = (
            (AgyPrivacyModel, "agy"),
            (ClaudePrivacyModel, "claude"),
            (CodexPrivacyModel, "codex"),
            (OpenCodePrivacyModel, "opencode"),
            (PiPrivacyModel, "pi"),
        )
        for _profile_type, tool in profiles:
            module = importlib.import_module("src.models.privacy.%s" % tool)
            profile = module.default_profile()
            self.assertEqual(profile.tool, tool)
            egress_fields = set(profile.keep_fields + profile.hmac_fields)
            self.assertFalse({"prompt", "response", "content"} & egress_fields)
            self.assertTrue(profile.drop_fields)
            self.assertIn("account_id", profile.hmac_fields)
            self.assertIn("installation_id", profile.hmac_fields)

        with self.assertRaises(ValueError):
            AgyPrivacyModel(
                tool="agy",
                policy_version="invalid",
                keep_fields=("session_id",),
                drop_fields=("session_id",),
            )

    def test_canonical_attributes_have_no_content_fields(self):
        canonical_types = (
            AgyCanonicalEvent,
            ClaudeCanonicalEvent,
            CodexCanonicalEvent,
            OpenCodeCanonicalEvent,
            PiCanonicalEvent,
        )
        forbidden = {"prompt", "response", "content", "command", "tool_args"}
        for event_type in canonical_types:
            names = {item.name for item in fields(event_type)}
            self.assertFalse(forbidden & names)
        pi_attribute_names = {item.name for item in fields(PiCanonicalAttributes)}
        self.assertFalse(forbidden & pi_attribute_names)

    def test_pi_source_matches_observed_session_metadata(self):
        source = PiSourceRecord(
            source_record_id="entry-1",
            source=SourceReference(source_kind="jsonl", source_key="pi-session"),
            session_id="session-1",
            model_name="provider/model",
            entry_type="message",
            entry_id="entry-1",
            parent_entry_id="entry-0",
            session_cwd="/local/project",
            session_version=3,
            response_id="response-1",
            provider_id="provider",
            model_id="provider/model",
            api="openai-completions",
            role="assistant",
            stop_reason="stop",
            raw_stop_reason="stop",
            thinking_level="medium",
            raw_cost={"input": 0.1, "output": 0.2, "total": 0.3},
            usage=TokenUsage(
                input_tokens=10,
                output_tokens=5,
                reasoning_tokens=2,
                cache_read_tokens=3,
                cache_write_tokens=1,
            ),
        )
        self.assertEqual(source.entry_type, "message")
        self.assertEqual(source.raw_cost["total"], 0.3)
        self.assertEqual(source.usage.reasoning_tokens, 2)

        from src.models.privacy.pi import default_profile

        profile = default_profile()
        self.assertIn("raw_cost", profile.keep_fields)
        self.assertIn("session_cwd", profile.hmac_fields)
        self.assertIn("thinking", profile.drop_fields)

    def test_analytical_and_storage_models_construct(self):
        timestamp = datetime(2026, 8, 19, tzinfo=timezone.utc)
        common = dict(
            event_key="event-1",
            event_time=timestamp,
            device_key="device-1",
            provider="example",
            client="example-cli",
            model_name="model",
            project_key=None,
            usage=TokenUsage(input_tokens=1),
            cost=CostObservation(amount=None),
            activity=ActivityMetrics(),
            source_quality="observed",
        )
        for fact_type in (
            AgyUsageFact,
            ClaudeUsageFact,
            CodexUsageFact,
            OpenCodeUsageFact,
            PiUsageFact,
        ):
            self.assertIsInstance(fact_type(**common), UsageFact)

        storage_common = dict(
            event_key="event-1",
            event_id="event-1",
            event_version=1,
            revision_hash="revision-1",
            provider="example",
            client="example-cli",
            event_time=timestamp,
            source_quality="observed",
            extension_namespace="example",
        )
        for event_type in (
            AgyStorageEvent,
            ClaudeStorageEvent,
            CodexStorageEvent,
            OpenCodeStorageEvent,
            PiStorageEvent,
        ):
            self.assertIsNotNone(event_type(**storage_common).logical_scope)


if __name__ == "__main__":
    unittest.main()
