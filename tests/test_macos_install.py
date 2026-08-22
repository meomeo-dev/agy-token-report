import plistlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.collector import macos_install
from src.collector.macos_install_types import (
    InstallPaths,
    InstallerError,
    PLIST_FOREIGN,
    PLIST_MISSING,
    PLIST_OWNED,
    SERVICE_FOREIGN,
    SERVICE_NOT_LOADED,
    SERVICE_OWNED,
    SERVICE_LABEL,
)


class TestMacOSInstallOwnership(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        base = Path(self.directory.name)
        self.root = base / "agy-token-report-root"
        self.plist = base / "LaunchAgents" / (SERVICE_LABEL + ".plist")
        self.paths = InstallPaths(self.root, self.plist)
        self.canonical_patch = patch(
            "src.collector.macos_install_ops.canonical_plist_path",
            return_value=self.plist,
        )
        self.canonical_patch.start()

    def tearDown(self):
        self.canonical_patch.stop()
        self.directory.cleanup()

    def write_plist(self, payload):
        self.plist.parent.mkdir(parents=True, exist_ok=True)
        with self.plist.open("wb") as handle:
            plistlib.dump(payload, handle)

    def test_noncanonical_plist_is_rejected_before_any_write(self):
        foreign = self.plist.with_name("other.plist")
        foreign.parent.mkdir(parents=True, exist_ok=True)
        foreign.write_text("do not replace", encoding="utf-8")
        paths = InstallPaths(self.root, foreign)

        with self.assertRaisesRegex(InstallerError, "canonical"):
            macos_install._assert_plist_path(paths)
        self.assertEqual(foreign.read_text(encoding="utf-8"), "do not replace")

    def test_final_plist_symlink_is_rejected(self):
        canary = Path(self.directory.name) / "plist-canary"
        canary.write_text("do not replace", encoding="utf-8")
        self.plist.parent.mkdir(parents=True, exist_ok=True)
        self.plist.symlink_to(canary)

        with self.assertRaisesRegex(InstallerError, "symlink"):
            macos_install._assert_plist_path(self.paths)
        self.assertEqual(canary.read_text(encoding="utf-8"), "do not replace")

    def test_existing_foreign_plist_is_rejected(self):
        self.write_plist(
            {
                "Label": SERVICE_LABEL,
                "ProgramArguments": ["/unrelated/program"],
            }
        )

        with self.assertRaisesRegex(InstallerError, "not product-owned"):
            macos_install._assert_existing_plist_ownership(self.paths)
        self.assertEqual(macos_install._plist_state(self.paths), PLIST_FOREIGN)

    def test_write_does_not_replace_foreign_plist(self):
        original = {"Label": "com.other.service", "Marker": "keep"}
        self.write_plist(original)

        with self.assertRaisesRegex(InstallerError, "not product-owned"):
            macos_install._write_plist(self.paths, 900)
        with self.plist.open("rb") as handle:
            self.assertEqual(plistlib.load(handle), original)

    def test_install_checks_plist_before_creating_install_root(self):
        self.write_plist({"Label": "com.other.service"})
        with patch.object(macos_install, "ensure_private_dir") as ensure_dir:
            with self.assertRaisesRegex(InstallerError, "not product-owned"):
                macos_install._install(self.paths, Path("missing.whl"), "python", 900)
        ensure_dir.assert_not_called()
        self.assertFalse(self.root.exists())

    @unittest.skipUnless(sys.platform == "darwin", "Darwin lexical path semantics")
    def test_purge_confirmation_accepts_lexical_var_path(self):
        root = Path(self.directory.name) / "agy-token-report-root"
        root.mkdir()
        if not str(root).startswith("/var/"):
            self.skipTest("temporary directory is not under /var")
        with patch.object(macos_install, "_stop_service"), patch.object(
            macos_install, "_remove_plist"
        ), patch.object(macos_install, "_purge_root") as purge:
            macos_install._uninstall(self.paths, purge=True, confirmation=str(root))
        purge.assert_called_once_with(root)

    def test_product_plist_is_owned(self):
        self.write_plist(macos_install._plist_payload(self.paths, 900))

        self.assertTrue(macos_install._plist_is_owned(self.paths))
        self.assertEqual(macos_install._plist_state(self.paths), PLIST_OWNED)

    def test_malformed_or_boolean_interval_plist_is_not_owned(self):
        self.plist.parent.mkdir(parents=True, exist_ok=True)
        self.plist.write_bytes(b"not a plist")
        self.assertFalse(macos_install._plist_is_owned(self.paths))

        self.write_plist(
            dict(macos_install._plist_payload(self.paths, 900), StartInterval=True)
        )
        self.assertFalse(macos_install._plist_is_owned(self.paths))

    def test_missing_plist_has_explicit_state(self):
        self.assertEqual(macos_install._plist_state(self.paths), PLIST_MISSING)

    def service_result(self, output, returncode=0):
        return subprocess.CompletedProcess(
            ["launchctl", "print"],
            returncode,
            stdout=output,
            stderr="",
        )

    def test_service_state_distinguishes_not_loaded_owned_and_foreign(self):
        owned_output = (
            "path = "
            + str(self.plist)
            + "\nprogram = "
            + str(self.root / "current" / "venv" / "bin" / "agy-collector")
            + "\n"
        )
        foreign_output = (
            "path = "
            + str(Path(self.directory.name) / "other" / "collector.plist")
            + "\nprogram = /other/agy-collector\n"
        )
        with patch.object(
            macos_install,
            "_service_print",
            return_value=self.service_result("", returncode=113),
        ):
            self.assertEqual(
                macos_install._service_state(self.paths), SERVICE_NOT_LOADED
            )
        with patch.object(
            macos_install,
            "_service_print",
            return_value=self.service_result(owned_output),
        ):
            self.assertEqual(macos_install._service_state(self.paths), SERVICE_OWNED)
        with patch.object(
            macos_install,
            "_service_print",
            return_value=self.service_result(foreign_output),
        ):
            self.assertEqual(
                macos_install._service_state(self.paths), SERVICE_FOREIGN
            )

    def test_service_matching_requires_exact_paths(self):
        output = (
            "path = "
            + str(self.plist)
            + ".bak\nprogram = "
            + str(self.root / "current" / "venv" / "bin" / "agy-collector")
            + "-foreign\n"
        )
        self.assertFalse(macos_install._launchctl_output_matches(self.paths, output))

    def test_status_does_not_attribute_foreign_service_to_current_root(self):
        foreign_output = (
            "path = /tmp/other/com.agy-token-report.collector.plist\n"
            "program = /tmp/other/agy-collector\n"
        )
        with patch.object(
            macos_install,
            "_service_print",
            return_value=self.service_result(foreign_output),
        ):
            status = macos_install._status(self.paths)

        self.assertEqual(status["service_state"], SERVICE_FOREIGN)
        self.assertFalse(status["service_loaded"])
        self.assertFalse(status["service_owned"])

    def test_start_refuses_foreign_loaded_service(self):
        self.write_plist(macos_install._plist_payload(self.paths, 900))
        foreign_output = (
            "path = /tmp/other/com.agy-token-report.collector.plist\n"
            "program = /tmp/other/agy-collector\n"
        )
        with patch.object(
            macos_install,
            "_service_print",
            return_value=self.service_result(foreign_output),
        ), patch.object(macos_install, "_run_launchctl") as launchctl:
            with self.assertRaisesRegex(InstallerError, "another install root"):
                macos_install._start_service(self.paths)
        launchctl.assert_not_called()

    def test_remove_refuses_foreign_plist_without_deleting_it(self):
        self.write_plist({"Label": "com.other.service"})

        with self.assertRaisesRegex(InstallerError, "not product-owned"):
            macos_install._remove_plist(self.paths)
        self.assertTrue(self.plist.exists())


if __name__ == "__main__":
    unittest.main()
