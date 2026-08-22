import base64
import json
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.collector import cli
from src.collector.key_lifecycle import (
    KEYCHAIN_SERVICE,
    KeyLifecycleError,
    KeyLifecycleManager,
)
from src.collector.key_management import (
    AnalysisPrivateKey,
    encrypt_envelope,
    decrypt_envelope,
)


class MemoryKeychain:
    def __init__(self):
        self.values = {}
        self.closed = False

    def put(self, key_id, secret):
        self.values[key_id] = bytes(secret)

    def get(self, key_id):
        return self.values.get(key_id)

    def delete(self, key_id):
        return self.values.pop(key_id, None) is not None

    def close(self):
        self.closed = True


class TestKeyLifecycle(unittest.TestCase):
    def manager(self, directory, *, clock=None):
        return KeyLifecycleManager(
            Path(directory) / "analysis-key-manifest.json",
            service=KEYCHAIN_SERVICE,
            keychain=MemoryKeychain(),
            clock=clock,
        )

    def test_generate_persists_only_public_manifest_and_keychain_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = self.manager(directory)
            try:
                record = manager.generate("analysis-2026-01")
                manifest_path = Path(directory) / "analysis-key-manifest.json"
                payload = json.loads(manifest_path.read_text(encoding="utf-8"))
                self.assertEqual(record.state, "active")
                self.assertEqual(payload["active_key_id"], record.key_id)
                self.assertEqual(payload["keys"][record.key_id]["recipient"], record.recipient)
                self.assertNotIn("private_key", manifest_path.read_text(encoding="utf-8"))
                self.assertEqual(stat.S_IMODE(manifest_path.stat().st_mode), 0o600)
                self.assertEqual(
                    stat.S_IMODE(manifest_path.parent.stat().st_mode), 0o700
                )
                loaded = manager.load_private_key(record.key_id)
                self.assertIsInstance(loaded, AnalysisPrivateKey)
                self.assertEqual(len(loaded.private_key_bytes()), 32)
            finally:
                manager.close()

    def test_rotation_keeps_old_key_for_historical_envelope(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = self.manager(directory)
            try:
                old = manager.generate("analysis-old")
                payload = b"historical ciphertext payload"
                envelope = encrypt_envelope(
                    payload,
                    record_to_recipient(old),
                    payload_hash=_sha256(payload),
                )
                new = manager.rotate("analysis-new")
                self.assertEqual(manager.recipient().key_id, new.key_id)
                status = manager.status()
                states = {item["key_id"]: item["state"] for item in status["keys"]}
                self.assertEqual(states, {"analysis-old": "retired", "analysis-new": "active"})
                self.assertEqual(
                    decrypt_envelope(envelope, manager.load_private_key(old.key_id)),
                    payload,
                )
            finally:
                manager.close()

    def test_revoke_removes_old_key_and_preserves_public_history(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = self.manager(directory)
            try:
                old = manager.generate("analysis-old")
                manager.rotate("analysis-new")
                revoked = manager.revoke(old.key_id)
                self.assertEqual(revoked.state, "revoked")
                self.assertNotIn(old.key_id, manager._keychain.values)
                with self.assertRaises(KeyLifecycleError):
                    manager.load_private_key(old.key_id)
                states = {
                    item["key_id"]: item["state"]
                    for item in manager.status()["keys"]
                }
                self.assertEqual(states[old.key_id], "revoked")
                self.assertEqual(manager.revoke(old.key_id).state, "revoked")
                with self.assertRaises(KeyLifecycleError):
                    manager.revoke("analysis-new")
            finally:
                manager.close()

    def test_manifest_rejects_private_fields_and_broad_permissions(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "analysis-key-manifest.json"
            path.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "service": KEYCHAIN_SERVICE,
                        "active_key_id": None,
                        "keys": {},
                        "private_key": "canary",
                    }
                ),
                encoding="utf-8",
            )
            path.chmod(0o600)
            manager = KeyLifecycleManager(
                path, service=KEYCHAIN_SERVICE, keychain=MemoryKeychain()
            )
            try:
                with self.assertRaises(KeyLifecycleError):
                    manager.status()
            finally:
                manager.close()

            path.write_text("{}", encoding="utf-8")
            path.chmod(0o644)
            manager = KeyLifecycleManager(
                path, service=KEYCHAIN_SERVICE, keychain=MemoryKeychain()
            )
            try:
                with self.assertRaises(KeyLifecycleError):
                    manager.status()
            finally:
                manager.close()

    def test_cli_never_prints_private_key(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = self.manager(directory)
            try:
                with patch.object(cli, "KeyLifecycleManager", return_value=manager):
                    from io import StringIO
                    import contextlib

                    output = StringIO()
                    with contextlib.redirect_stdout(output):
                        code = cli.main(
                            [
                                "key",
                                "generate",
                                "--key-id",
                                "cli-key",
                                "--manifest",
                                str(Path(directory) / "analysis-key-manifest.json"),
                            ]
                        )
                self.assertEqual(code, 0)
                rendered = output.getvalue()
                secret = base64.urlsafe_b64encode(
                    manager._keychain.values["cli-key"]
                ).decode("ascii").rstrip("=")
                self.assertNotIn(secret, rendered)
                self.assertIn("recipient", rendered)
                self.assertNotIn("private", rendered.lower())
            finally:
                manager.close()


def record_to_recipient(record):
    from src.collector.key_management import RecipientKey

    return RecipientKey.parse(record.recipient)


def _sha256(value):
    import hashlib

    return hashlib.sha256(value).hexdigest()


if __name__ == "__main__":
    unittest.main()
