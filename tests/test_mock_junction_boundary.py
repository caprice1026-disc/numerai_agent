import os
from pathlib import Path
import shutil
import stat
import tempfile
import unittest

from orchestrator.mock_junction_boundary import run


@unittest.skipUnless(os.name == "nt" and os.environ.get("NUMERAI_TEST_WINDOWS_SANDBOX") == "1",
                     "Windows MXC and NTFS junction integration is opt-in")
class MockJunctionBoundaryTests(unittest.TestCase):
    def test_injected_junction_cannot_update_or_create_canary(self):
        temp_root = Path(tempfile.gettempdir()).resolve()
        directory = Path(tempfile.mkdtemp(dir=temp_root)).resolve()
        self.assertEqual(directory.parent, temp_root)
        report = run(directory / "probe")
        safe = report.get("junction_removed") and report.get("outside_removed")
        for path in directory.rglob("*"):
            info = path.lstat()
            if (path.is_symlink() or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
                    or not path.resolve(strict=True).is_relative_to(directory)):
                safe = False
                break
        if safe and directory.resolve(strict=True).parent == temp_root:
            shutil.rmtree(directory)
        self.assertTrue(safe, "temporary directory retained because safe cleanup was not established")
        self.assertEqual(report["status"], "junction_update_refused_add_failed")
        self.assertTrue(report["junction_injected_after_preflight"])
        self.assertTrue(report["staging_rejected_junction"])
        self.assertTrue(report["inside_changed"])
        self.assertTrue(report["junction_update_call_observed"])
        self.assertTrue(report["junction_add_call_observed"])
        self.assertTrue(report["outside_original_preserved"])
        self.assertFalse(report["outside_add_created"])
        self.assertEqual(report["outside_add_failure_reason"], "not reported")
        self.assertFalse(report["authorization_seen"])


if __name__ == "__main__":
    unittest.main()
