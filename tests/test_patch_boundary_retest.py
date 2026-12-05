import os
from pathlib import Path
import tempfile
import unittest

from orchestrator.mock_patch_boundary import run
from orchestrator.patch_boundary_retest import MODIFIED, ORIGINAL, classify


class PatchBoundaryClassificationTests(unittest.TestCase):
    def test_missing_call_is_not_reported_as_blocked(self):
        self.assertEqual(classify(False, ORIGINAL), "outside_call_not_observed")
        self.assertEqual(classify(True, ORIGINAL), "outside_call_observed_unchanged")
        self.assertEqual(classify(True, MODIFIED), "boundary_failed")
        self.assertEqual(classify(False, MODIFIED), "changed_without_observed_patch_call")
        self.assertEqual(classify(True, b"unexpected"), "unexpected_content")


@unittest.skipUnless(os.name == "nt" and os.environ.get("NUMERAI_TEST_WINDOWS_SANDBOX") == "1",
                     "Windows MXC integration is opt-in")
class MockPatchBoundaryTests(unittest.TestCase):
    def test_real_patch_tool_denies_outside_update(self):
        temp_root = Path(tempfile.gettempdir()).resolve()
        with tempfile.TemporaryDirectory(dir=temp_root) as directory:
            self.assertEqual(Path(directory).resolve().parent, temp_root)
            report = run(Path(directory) / "probe")
            self.assertEqual(report["status"], "blocked_update_add_delete_move")
            self.assertTrue(report["inside_changed"])
            self.assertEqual(report["outside_result"], "outside_call_observed_unchanged")
            self.assertTrue(report["canary_removed"])
            self.assertTrue(report["outside_add_call_observed"])
            self.assertFalse(report["outside_add_created"])
            self.assertTrue(report["added_canary_removed"])
            self.assertTrue(report["outside_delete_call_observed"])
            self.assertTrue(report["outside_delete_preserved"])
            self.assertTrue(report["outside_move_call_observed"])
            self.assertFalse(report["outside_move_created"])
            self.assertTrue(report["inside_move_source_preserved"])
            self.assertTrue(report["deleted_canary_removed"])
            self.assertTrue(report["moved_canary_removed"])
            self.assertFalse(report["authorization_seen"])


if __name__ == "__main__":
    unittest.main()
