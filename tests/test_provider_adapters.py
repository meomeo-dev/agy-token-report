import json
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from src.collector import CollectorRuntime
from src.collector.adapters import (
    ClaudeAdapter,
    ClaudeAdapterConfig,
    CodexAdapter,
    CodexAdapterConfig,
    OpenCodeAdapter,
    OpenCodeAdapterConfig,
    PiAdapter,
    PiAdapterConfig,
)
from src.collector.adapters.jsonl import read_jsonl, source_reference
from src.models.privacy.claude import default_profile as claude_profile
from src.models.privacy.codex import default_profile as codex_profile
from src.models.privacy.opencode import default_profile as opencode_profile
from src.models.privacy.pi import default_profile as pi_profile


FIXTURES = Path(__file__).parent / "fixtures" / "collector"
INSTALL_SECRET = b"provider-adapter-install-secret"
ACCOUNT_SECRET = b"shared-account-secret"


def copy_fixture(tool, name, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(FIXTURES / tool / name, destination)
    return destination


def create_opencode_database(path, *, drift=False):
    connection = sqlite3.connect(path)
    if drift:
        connection.executescript(
            """
            CREATE TABLE message (
              id text PRIMARY KEY, session_id text NOT NULL,
              time_created integer NOT NULL, time_updated integer NOT NULL,
              data text NOT NULL
            );
            CREATE TABLE part (
              id text PRIMARY KEY, message_id text NOT NULL,
              session_id text NOT NULL, time_created integer NOT NULL,
              time_updated integer NOT NULL, data blob NOT NULL
            );
            CREATE TABLE session (
              id text PRIMARY KEY, project_id text NOT NULL,
              workspace_id text, parent_id text
            );
            """
        )
        connection.commit()
        connection.close()
        return path

    connection.executescript((FIXTURES / "opencode" / "schema.sql").read_text())
    timestamp = 1787216582000
    connection.execute(
        """INSERT INTO session (
               id, project_id, workspace_id, parent_id, slug, directory, path,
               title, version, cost, tokens_input, tokens_output,
               tokens_reasoning, tokens_cache_read, tokens_cache_write,
               time_created, time_updated
           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            "opencode-session",
            "opencode-project-canary",
            "opencode-workspace-canary",
            None,
            "fixture",
            "/private/opencode/directory-canary",
            "/private/opencode/path-canary",
            "OPENCODE_TITLE_CANARY",
            "test",
            0.003,
            100,
            25,
            5,
            40,
            3,
            timestamp,
            timestamp,
        ),
    )
    message = {
        "role": "assistant",
        "model": {
            "providerID": "openai",
            "modelID": "gpt-test",
            "variant": "standard",
        },
        "tokens": {
            "input": 100,
            "output": 25,
            "reasoning": 5,
            "cache": {"read": 40, "write": 3},
            "total": 173,
        },
        "cost": 0.003,
        "finish": "stop",
        "time": {"created": timestamp, "completed": timestamp + 1000},
        "parentID": "opencode-parent-canary",
        "text": "OPENCODE_MESSAGE_CONTENT_CANARY",
        "snapshot": "OPENCODE_SNAPSHOT_CANARY",
    }
    connection.execute(
        """INSERT INTO message (
               id, session_id, time_created, time_updated, data
           ) VALUES (?, ?, ?, ?, ?)""",
        (
            "opencode-message",
            "opencode-session",
            timestamp,
            timestamp + 1000,
            json.dumps(message),
        ),
    )
    parts = (
        {
            "type": "text",
            "text": "OPENCODE_PART_CONTENT_CANARY",
        },
        {
            "type": "tool",
            "input": {"command": "OPENCODE_COMMAND_CANARY"},
            "output": "OPENCODE_TOOL_OUTPUT_CANARY",
        },
    )
    for index, part in enumerate(parts):
        connection.execute(
            """INSERT INTO part (
                   id, message_id, session_id, time_created, time_updated, data
               ) VALUES (?, ?, ?, ?, ?, ?)""",
            (
                "part-%s" % index,
                "opencode-message",
                "opencode-session",
                timestamp + index,
                timestamp + index,
                json.dumps(part),
            ),
        )
    connection.commit()
    connection.close()
    return path


class TestProviderAdapters(unittest.TestCase):
    def runtime(self, profiles, *, device="device-a", account_secret=ACCOUNT_SECRET):
        return CollectorRuntime(
            ":memory:",
            device_key=device,
            install_secret=INSTALL_SECRET,
            account_secret=account_secret,
            privacy_profiles=profiles,
        )

    def test_claude_delta_cursor_and_privacy_projection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            journal = copy_fixture("claude", "usage.jsonl", root / "usage.jsonl")
            adapter = ClaudeAdapter(
                ClaudeAdapterConfig(
                    root=root,
                    device_key="device-a",
                    install_secret=INSTALL_SECRET,
                    account_resolver=lambda _record: "claude-account@example.invalid",
                )
            )
            with self.runtime({"claude": claude_profile()}) as runtime:
                first = runtime.collect_adapter(adapter)
                self.assertEqual(first.accepted_events, 1)
                self.assertNotIn("partial_parse", first.diagnostic_codes)
                payload = json.loads(runtime.outbox_store.pending()[0].payload_json)
                self.assertEqual(payload["observation_mode"], "delta")
                self.assertEqual(payload["usage"]["input_tokens"], 120)
                self.assertTrue(payload["account_key"].startswith("hmac:"))
                self.assertTrue(payload["session_key"].startswith("hmac:"))
                self.assertTrue(payload["turn_key"].startswith("hmac:"))
                encoded = json.dumps(payload)
                for canary in (
                    "CLAUDE_CONTENT_CANARY",
                    "claude-account@example.invalid",
                    "/private/claude",
                    "secret-branch-canary",
                ):
                    self.assertNotIn(canary, encoded)

                with journal.open("a", encoding="utf-8") as handle:
                    handle.write(
                        json.dumps(
                            {
                                "type": "assistant",
                                "uuid": "assistant-entry-2",
                                "sessionId": "claude-session",
                                "timestamp": "2026-08-20T10:00:02Z",
                                "message": {
                                    "id": "claude-message-2",
                                    "role": "assistant",
                                    "model": "claude-sonnet-test",
                                    "content": "CLAUDE_APPEND_CONTENT_CANARY",
                                    "usage": {"input_tokens": 5, "output_tokens": 2},
                                },
                            }
                        )
                        + "\n"
                    )
                second = runtime.collect_adapter(adapter)
                self.assertEqual(second.accepted_events, 1)
                self.assertEqual(runtime.outbox_store.pending_count(), 2)

    def test_codex_preserves_cumulative_and_last_usage(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            copy_fixture("codex", "token-count.jsonl", root / "rollout.jsonl")
            adapter = CodexAdapter(
                CodexAdapterConfig(
                    root=root,
                    device_key="device-a",
                    install_secret=INSTALL_SECRET,
                )
            )
            with self.runtime({"codex": codex_profile()}) as runtime:
                summary = runtime.collect_adapter(adapter)
                self.assertEqual(summary.accepted_events, 1)
                payload = json.loads(runtime.outbox_store.pending()[0].payload_json)
                self.assertEqual(payload["observation_mode"], "cumulative")
                self.assertEqual(payload["usage"]["input_tokens"], 20)
                self.assertEqual(
                    payload["attributes"]["cumulative_usage"]["total_tokens"],
                    290,
                )
                self.assertEqual(
                    payload["attributes"]["coverage"]["model_context_window"],
                    200000,
                )
                self.assertNotIn("CODEX_CONTENT_CANARY", json.dumps(payload))

    def test_codex_probe_reaches_token_count_after_rollout_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            journal = root / "rollout.jsonl"
            metadata = [
                json.dumps(
                    {
                        "timestamp": "2026-08-20T10:01:00Z",
                        "type": "event_msg",
                        "payload": {"type": "status"},
                    }
                )
                for _index in range(80)
            ]
            token_count = (
                FIXTURES / "codex" / "token-count.jsonl"
            ).read_text().strip()
            journal.write_text("\n".join(metadata + [token_count]) + "\n")
            adapter = CodexAdapter(
                CodexAdapterConfig(
                    root=root,
                    device_key="device-a",
                    install_secret=INSTALL_SECRET,
                )
            )
            source = adapter.discover_sources()[0]
            selection = adapter.select_model(adapter.fingerprint_source(source))
            self.assertEqual(selection.status, "matched")

    def test_opencode_sqlite_is_read_only_and_content_free(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = create_opencode_database(root / "opencode.db")
            before = database.read_bytes()
            adapter = OpenCodeAdapter(
                OpenCodeAdapterConfig(
                    database_root=root,
                    device_key="device-a",
                    install_secret=INSTALL_SECRET,
                    account_resolver=lambda _record: "opencode-account@example.invalid",
                )
            )
            with self.runtime({"opencode": opencode_profile()}) as runtime:
                summary = runtime.collect_adapter(adapter)
                self.assertEqual(summary.accepted_events, 1)
                payload = json.loads(runtime.outbox_store.pending()[0].payload_json)
                self.assertEqual(payload["usage"]["cache_read_tokens"], 40)
                self.assertEqual(payload["attributes"]["part_types"], ["text", "tool"])
                self.assertTrue(payload["project_key"].startswith("hmac:"))
                encoded = json.dumps(payload)
                for canary in (
                    "OPENCODE_MESSAGE_CONTENT_CANARY",
                    "OPENCODE_PART_CONTENT_CANARY",
                    "OPENCODE_COMMAND_CANARY",
                    "OPENCODE_TOOL_OUTPUT_CANARY",
                    "/private/opencode",
                    "opencode-account@example.invalid",
                ):
                    self.assertNotIn(canary, encoded)
            self.assertEqual(database.read_bytes(), before)

    def test_opencode_schema_drift_is_incompatible(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            create_opencode_database(root / "drift.db", drift=True)
            adapter = OpenCodeAdapter(
                OpenCodeAdapterConfig(
                    database_root=root,
                    device_key="device-a",
                    install_secret=INSTALL_SECRET,
                )
            )
            with self.runtime({"opencode": opencode_profile()}) as runtime:
                summary = runtime.collect_adapter(adapter)
                self.assertEqual(summary.accepted_events, 0)
                self.assertIn("model_incompatible", summary.diagnostic_codes)
                self.assertEqual(runtime.outbox_store.pending_count(), 0)

    def test_pi_milliseconds_usage_cost_and_privacy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            copy_fixture("pi", "session.jsonl", root / "session.jsonl")
            adapter = PiAdapter(
                PiAdapterConfig(
                    root=root,
                    device_key="device-a",
                    install_secret=INSTALL_SECRET,
                )
            )
            with self.runtime({"pi": pi_profile()}) as runtime:
                summary = runtime.collect_adapter(adapter)
                self.assertEqual(summary.accepted_events, 1)
                payload = json.loads(runtime.outbox_store.pending()[0].payload_json)
                self.assertEqual(payload["usage"]["reasoning_tokens"], 5)
                self.assertEqual(payload["attributes"]["total_tokens"], 173)
                self.assertEqual(payload["attributes"]["raw_cost"]["total_cost"], 0.0038)
                self.assertEqual(payload["cost"]["amount"], 0.0038)
                self.assertTrue(payload["event_time"].endswith("+00:00"))
                encoded = json.dumps(payload)
                for canary in (
                    "PI_CONTENT_CANARY",
                    "PI_THINKING_CANARY",
                    "/private/pi",
                ):
                    self.assertNotIn(canary, encoded)

    def test_jsonl_bad_line_incomplete_tail_and_rebuild_generation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "events.jsonl"
            path.write_bytes(b'{"type":"ok"}\nnot-json\n{"type":')
            first = read_jsonl(path)
            self.assertEqual(len(first.records), 1)
            self.assertEqual(first.malformed_count, 1)
            self.assertTrue(first.incomplete)
            self.assertLess(first.next_offset, path.stat().st_size)
            with path.open("ab") as handle:
                handle.write(b'"completed"}\n')
            second = read_jsonl(path, offset=first.next_offset)
            self.assertEqual(second.records[0][2]["type"], "completed")

            before = source_reference(
                path,
                secret=INSTALL_SECRET,
                source_schema_version="fixture-v1",
                namespace="fixture",
            )
            path.write_text('{"type":"replacement"}\n')
            after = source_reference(
                path,
                secret=INSTALL_SECRET,
                source_schema_version="fixture-v1",
                namespace="fixture",
            )
            self.assertEqual(before.source_key, after.source_key)
            self.assertNotEqual(before.source_generation, after.source_generation)

    def test_provider_failure_isolated_from_pi_success(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pi_root = root / "pi"
            copy_fixture("pi", "session.jsonl", pi_root / "session.jsonl")
            adapters = (
                ClaudeAdapter(
                    ClaudeAdapterConfig(
                        root=root / "missing-claude",
                        device_key="device-a",
                        install_secret=INSTALL_SECRET,
                    )
                ),
                PiAdapter(
                    PiAdapterConfig(
                        root=pi_root,
                        device_key="device-a",
                        install_secret=INSTALL_SECRET,
                    )
                ),
            )
            profiles = {"claude": claude_profile(), "pi": pi_profile()}
            with self.runtime(profiles) as runtime:
                summaries = runtime.collect_all(adapters)
                self.assertEqual(summaries[0].accepted_events, 0)
                self.assertIn("not_installed", summaries[0].diagnostic_codes)
                self.assertEqual(summaries[1].accepted_events, 1)
                self.assertEqual(runtime.outbox_store.pending_count(), 1)


if __name__ == "__main__":
    unittest.main()
