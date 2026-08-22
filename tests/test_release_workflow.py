import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SHA_USE_RE = re.compile(
    r"^\s*(?:-\s*)?uses:\s+[^\s@]+@([0-9a-f]{40})\s*$", re.MULTILINE
)


class TestReleaseWorkflowContract(unittest.TestCase):
    def setUp(self):
        self.release = (ROOT / ".github/workflows/release.yml").read_text(
            encoding="utf-8"
        )
        self.ci = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")

    def test_release_workflow_has_manual_non_publish_entry(self):
        self.assertIn("workflow_dispatch: {}", self.release)
        self.assertIn("actions/upload-artifact@", self.release)
        self.assertIn("github.event_name == 'push'", self.release)
        self.assertIn("startsWith(github.ref, 'refs/tags/v')", self.release)
        publish_block = self.release.split("  publish:", 1)[1]
        self.assertIn("softprops/action-gh-release@", publish_block)
        self.assertNotIn("softprops/action-gh-release@", self.release.split("  publish:", 1)[0])

    def test_all_third_party_action_refs_are_commit_pinned(self):
        for workflow in (self.release, self.ci):
            refs = SHA_USE_RE.findall(workflow)
            self.assertGreaterEqual(len(refs), 2)
            self.assertEqual(len(refs), workflow.count("uses:"))
            for ref in refs:
                self.assertEqual(len(ref), 40)

    def test_release_workflow_requests_oidc_and_verifies_identity(self):
        self.assertIn("id-token: write", self.release)
        self.assertIn("token.actions.githubusercontent.com", self.release)
        self.assertIn("github.repository", self.release)
        self.assertIn("github.ref", self.release)
        self.assertIn("cosign verify-blob", self.release)

    def test_release_workflow_installs_built_wheel_before_importing_tests(self):
        self.assertIn("python -m pip install --no-input dist/*.whl", self.release)

    def test_manual_workflow_cannot_enter_publish_job(self):
        publish = self.release.split("  publish:", 1)[1]
        self.assertIn(
            "if: github.event_name == 'push' && startsWith(github.ref, 'refs/tags/v')",
            publish,
        )
        self.assertIn("needs: build-sign-verify", publish)


if __name__ == "__main__":
    unittest.main()
