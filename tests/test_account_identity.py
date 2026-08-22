import dataclasses
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.collector import (
    AccountBindingStore,
    AccountResolution,
    CollectorRuntime,
    PrivacyProjector,
    derive_account_key,
    open_state_database,
)
from src.collector.account_identity import AccountResolver
from src.collector.account_identity import MAX_ACCOUNT_FILE_BYTES
from src.collector.cli import _adapters
from src.collector.adapters import ClaudeAdapter, ClaudeAdapterConfig
from src.models import ModelProjectionVersions, RawAttributeEvent, SourceReference
from src.models.privacy.claude import default_profile


class TestAccountIdentity(unittest.TestCase):
    def test_account_key_is_stable_across_devices_and_namespaces(self):
        first = derive_account_key(b"shared", "OpenAI", " User@example.invalid ")
        second = derive_account_key(b"shared", "openai", "user@example.invalid")
        other_namespace = derive_account_key(b"shared", "anthropic", "user@example.invalid")
        other_secret = derive_account_key(b"other", "openai", "user@example.invalid")
        self.assertEqual(first, second)
        self.assertNotEqual(first, other_namespace)
        self.assertNotEqual(first, other_secret)
        self.assertNotIn("user@example.invalid", first)

    def test_resolver_only_reads_allowlisted_paths_and_is_bounded(self):
        resolver = AccountResolver(
            "claude",
            namespace="anthropic",
            record_paths=(("oauthAccount", "accountUuid"),),
        )
        result = resolver.resolve(
            {"oauthAccount": {"accountUuid": "Account@example.invalid"}, "content": "secret"}
        )
        self.assertEqual(result.status, "identified")
        self.assertEqual(result.identity, "account@example.invalid")
        self.assertEqual(resolver.resolve({"content": "secret"}).status, "missing")
        invalid = resolver.resolve({"oauthAccount": {"accountUuid": "x" * 513}})
        self.assertEqual(invalid.status, "invalid")

    def test_identity_file_is_bounded_and_symlink_target_is_safe(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            identity = root / "identity.json"
            identity.write_text(json.dumps({"userID": "account@example.invalid"}))
            resolver = AccountResolver(
                "claude",
                namespace="anthropic",
                record_paths=(),
                identity_file=identity,
                identity_paths=(("userID",),),
            )
            self.assertEqual(resolver.resolve({}).status, "identified")
            oversized = root / "oversized.json"
            oversized.write_bytes(b"x" * (MAX_ACCOUNT_FILE_BYTES + 1))
            oversized_resolver = AccountResolver(
                "claude",
                namespace="anthropic",
                record_paths=(),
                identity_file=oversized,
                identity_paths=(("userID",),),
            )
            self.assertEqual(oversized_resolver.resolve({}).status, "source_unavailable")

            target = root / "target.json"
            target.write_text(json.dumps({"userID": "symlink-account@example.invalid"}))
            link = root / "identity-link.json"
            link.symlink_to(target)
            link_resolver = AccountResolver(
                "claude",
                namespace="anthropic",
                record_paths=(),
                identity_file=link,
                identity_paths=(("userID",),),
            )
            self.assertEqual(link_resolver.resolve({}).status, "identified")

    def test_privacy_without_account_secret_is_explicit_and_content_free(self):
        projector = PrivacyProjector(b"install")
        event = dataclasses.replace(_event(
            account_id="account@example.invalid",
            account_namespace="anthropic",
            account_status="identified",
        ), account_key="unknown")
        projection = projector.project_event(event, default_profile())
        self.assertEqual(projection.event.account_key, "unknown")
        self.assertEqual(projection.event.account_status, "secret_unavailable")
        encoded = json.dumps(dataclasses.asdict(projection.event), default=str)
        self.assertNotIn("account@example.invalid", encoded)

    def test_account_without_namespace_stays_unidentified(self):
        projector = PrivacyProjector(b"install", hmac_secrets={"account": b"account"})
        event = dataclasses.replace(
            _event("account@example.invalid", account_namespace="anthropic"),
            account_namespace=None,
        )
        projection = projector.project_event(event, default_profile())
        self.assertEqual(projection.event.account_key, "unknown")
        self.assertEqual(projection.event.account_status, "invalid")

    def test_binding_history_supports_switch_and_repeated_observation(self):
        connection = open_state_database(":memory:")
        store = AccountBindingStore(connection, b"install")
        first_time = datetime(2026, 8, 20, 10, tzinfo=timezone.utc)
        second_time = first_time + timedelta(hours=1)
        first = store.observe(_event("account-a", first_time))
        repeated = store.observe(_event("account-a", second_time))
        switched = store.observe(_event("account-b", second_time + timedelta(minutes=1)))
        self.assertEqual(first.binding_key, repeated.binding_key)
        self.assertNotEqual(first.binding_key, switched.binding_key)
        rows = store.all()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0].binding_status, "closed")
        self.assertEqual(rows[1].binding_status, "active")
        self.assertIsNotNone(rows[0].valid_to)
        connection.close()

    def test_binding_scope_switches_accounts_even_when_namespace_matches(self):
        connection = open_state_database(":memory:")
        store = AccountBindingStore(connection, b"install")
        first = store.observe(_event("account-a"))
        second = store.observe(_event("account-b"))
        self.assertNotEqual(first.binding_key, second.binding_key)
        self.assertEqual(sum(row.binding_status == "active" for row in store.all()), 1)
        connection.close()

    def test_cli_builds_agy_and_jsonl_adapters_without_account_type_leak(self):
        config = {
            "providers": {
                "agy": {"root": "tests/fixtures/collector/agy"},
                "pi": {"root": "tests/fixtures/collector/pi"},
            }
        }
        adapters = _adapters(config, "device", b"install")
        self.assertEqual(tuple(adapter.name for adapter in adapters), ("agy", "pi"))
        self.assertIsNotNone(adapters[1].config.account_resolver)

    def test_runtime_writes_binding_with_event_and_preserves_switch_history(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            journal = root / "usage.jsonl"
            records = [
                {
                    "type": "assistant",
                    "uuid": "assistant-a",
                    "account_id": "account-a@example.invalid",
                    "sessionId": "session-a",
                    "timestamp": "2026-08-20T10:00:01Z",
                    "message": {
                        "id": "message-a",
                        "role": "assistant",
                        "model": "claude-test",
                        "usage": {"input_tokens": 1, "output_tokens": 1},
                    },
                },
                {
                    "type": "assistant",
                    "uuid": "assistant-b",
                    "account_id": "account-b@example.invalid",
                    "sessionId": "session-a",
                    "timestamp": "2026-08-20T10:01:01Z",
                    "message": {
                        "id": "message-b",
                        "role": "assistant",
                        "model": "claude-test",
                        "usage": {"input_tokens": 2, "output_tokens": 2},
                    },
                },
            ]
            journal.write_text("\n".join(json.dumps(record) for record in records) + "\n")
            adapter = ClaudeAdapter(
                ClaudeAdapterConfig(
                    root,
                    "device-a",
                    b"install",
                    account_resolver=lambda record: record.get("account_id"),
                )
            )
            with CollectorRuntime(
                ":memory:",
                device_key="device-a",
                install_secret=b"install",
                account_secret=b"account",
                privacy_profiles={"claude": default_profile()},
            ) as runtime:
                summary = runtime.collect_adapter(adapter)
                self.assertEqual(summary.accepted_events, 2)
                payloads = [
                    json.loads(item.payload_json)
                    for item in runtime.outbox_store.pending()
                ]
                self.assertEqual(len({item["binding_key"] for item in payloads}), 2)
                bindings = runtime.binding_store.all()
                self.assertEqual(len(bindings), 2)
                self.assertEqual(sum(item.binding_status == "active" for item in bindings), 1)
                self.assertEqual(sum(item.binding_status == "closed" for item in bindings), 1)


def _event(
    account_id: str,
    event_time: datetime = datetime(2026, 8, 20, 10, tzinfo=timezone.utc),
    *,
    account_namespace: str = "anthropic",
    account_status: str = "identified",
) -> RawAttributeEvent:
    account_key = derive_account_key(b"account", account_namespace, account_id)
    return RawAttributeEvent(
        event_id="hmac:" + "1" * 64,
        event_version=1,
        revision_hash="2" * 64,
        event_type="model_usage",
        event_time=event_time,
        observed_at=event_time + timedelta(minutes=1),
        device_id="hmac:" + "3" * 64,
        provider="claude",
        client="claude-code",
        source=SourceReference(
            source_kind="jsonl",
            source_key="hmac:" + "4" * 64,
            source_generation="hmac:" + "5" * 64,
        ),
        observation_mode="delta",
        parser_version="test",
        model_versions=ModelProjectionVersions(
            source_model_version="source",
            canonical_schema_version="canonical",
            privacy_policy_version="privacy",
            storage_schema_version="storage",
            analytical_projection_version="analytical",
            registry_revision="registry",
        ),
        account_namespace=account_namespace,
        account_key=account_key,
        account_status=account_status,
        tool_installation_key="hmac:" + "6" * 64,
        attributes={"account_id": account_id},
    )


if __name__ == "__main__":
    unittest.main()
