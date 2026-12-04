import os
import hashlib
from pathlib import Path
import shutil
import tempfile
import unittest

from orchestrator.freeze_real_candidate import MODEL_SHA, ROOT, freeze


@unittest.skipUnless(os.environ.get("NUMERAI_TEST_REAL") == "1", "local real-data artifacts and Docker are opt-in")
class FreezeRealCandidateTests(unittest.TestCase):
    def test_repeat_is_idempotent_and_changed_component_is_rejected(self):
        source = ROOT / "runs/real-live-1413-20261205-v3"
        candidate = ROOT / "runs/real-frozen-baseline-20261205"
        if not source.is_dir() or not candidate.is_dir():
            self.skipTest("local real-data run or candidate is unavailable")
        source_db = source / "registry.sqlite"
        source_hash = hashlib.sha256(source_db.read_bytes()).hexdigest()
        result = freeze(source, candidate)
        self.assertEqual(result["model_sha256"], MODEL_SHA)
        self.assertEqual(result["feature_count"], 100)
        runs = (ROOT / "runs").resolve(strict=True)
        if not runs.is_relative_to(ROOT.resolve()):
            raise ValueError("test temporary directory is outside the workspace")
        with tempfile.TemporaryDirectory(dir=runs) as temporary:
            parent = Path(temporary).resolve()
            self.assertEqual(parent.parent, runs)
            copied = parent / "candidate"
            shutil.copytree(candidate, copied)
            (copied / "components/model").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "existing candidate file differs"):
                freeze(source, copied)
            self.assertEqual(freeze(source, candidate), result)
        self.assertEqual(hashlib.sha256(source_db.read_bytes()).hexdigest(), source_hash)


if __name__ == "__main__":
    unittest.main()
