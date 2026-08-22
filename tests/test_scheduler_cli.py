import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

from src.collector.cli import _backend, _read_secret, main


class TestSchedulerCli(unittest.TestCase):
    def test_run_tick_loads_secret_file_without_printing_config(self):
        fixture = (
            Path(__file__).parent / "fixtures" / "collector" / "pi" / "session.jsonl"
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            secret = root / "install.secret"
            secret.write_bytes(b"cli-install-secret")
            secret.chmod(0o600)
            config = root / "collector.json"
            config.write_text(
                json.dumps(
                    {
                        "state_path": str(root / "state.db"),
                        "device_key": "device-cli",
                        "install_secret_file": str(secret),
                        "max_jitter_seconds": 0,
                        "providers": {"pi": {"root": str(fixture.parent)}},
                    }
                )
            )
            stdout = StringIO()
            stderr = StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                code = main(["run-tick", "--config", str(config)])
            self.assertEqual(code, 0)
            self.assertEqual(stdout.getvalue(), "")
            self.assertEqual(stderr.getvalue(), "")
            status_output = StringIO()
            with redirect_stdout(status_output):
                self.assertEqual(
                    main(["status", "--state-path", str(root / "state.db")]),
                    0,
                )
            status = json.loads(status_output.getvalue())
            self.assertEqual(status["last_tick"]["status"], "success")
            self.assertEqual(status["providers"]["pi"]["error_count"], 0)
            self.assertNotIn(str(root), status_output.getvalue())

    def test_secret_file_requires_private_permissions(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "secret"
            path.write_bytes(b"secret")
            path.chmod(0o644)
            with self.assertRaises(ValueError):
                _read_secret(path)

    def test_run_tick_configuration_error_is_redacted(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "bad.json"
            config.write_text("{}")
            stderr = StringIO()
            with redirect_stderr(stderr):
                code = main(["run-tick", "--config", str(config)])
            self.assertEqual(code, 2)
            self.assertEqual(stderr.getvalue().strip(), "collector_error")
            self.assertNotIn(str(config), stderr.getvalue())

    def test_backend_defaults_follow_platform_contract(self):
        self.assertIn(_backend(None), ("launchd", "systemd", "windows-task-scheduler"))
        self.assertEqual(_backend("launchd"), "launchd")

    def test_flush_requires_explicit_data_repository_gate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            secret = root / "secret"
            secret.write_bytes(b"flush-secret")
            secret.chmod(0o600)
            token = root / "token"
            token.write_bytes(b"github-token")
            token.chmod(0o600)
            config = root / "flush.json"
            config.write_text(
                json.dumps(
                    {
                        "state_path": str(root / "state.db"),
                        "device_key": "hmac:device",
                        "batch_secret_file": str(secret),
                        "recipient": "bad-recipient",
                        "repository": "org/data-events",
                        "github_token_file": str(token),
                        "data_repository": False,
                    }
                )
            )
            stderr = StringIO()
            with redirect_stderr(stderr):
                code = main(["flush", "--config", str(config)])
            self.assertEqual(code, 2)
            self.assertEqual(stderr.getvalue().strip(), "collector_error")


if __name__ == "__main__":
    unittest.main()
