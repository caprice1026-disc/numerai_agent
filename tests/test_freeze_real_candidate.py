import os
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from orchestrator.freeze_real_candidate import MODEL_SHA, ROOT, freeze
from orchestrator.real_candidate_package_probe import _validate_package_report, run as package_probe
from orchestrator.budget import Budget
from registry.store import Registry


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

    def test_packaging_probe_keeps_verified_artifacts_and_refuses_duplicate_run(self):
        source = ROOT / "runs/real-live-1413-20261205-v3"
        candidate = ROOT / "runs/real-frozen-baseline-20261205"
        output = ROOT / "runs/real-candidate-package-20261205-v3"
        if not source.is_dir() or not candidate.is_dir() or not output.is_dir():
            self.skipTest("local real-data run, candidate or package probe is unavailable")
        registry = Registry(output / "registry.sqlite")
        try:
            self.assertEqual(registry.get_trial("package-probe")["state"], "succeeded")
            self.assertTrue(all(registry.verify_artifact(name) for name in ("package", "predictions", "package-report")))
            self.assertEqual(Budget(registry).remaining("package-probe"), {"jobs": 0, "wall_seconds": 0})
            features = json.loads((candidate / "components/features").read_text(encoding="utf-8"))
            dependencies = json.loads((candidate / "components/dependencies").read_text(encoding="utf-8"))
            runtime = {name: dependencies[name] for name in ("python", "lightgbm", "cloudpickle")}
            report = json.loads((output / "package-output/package.json").read_text(encoding="utf-8"))
            _validate_package_report(report, registry.get_trial("package-probe")["definition"]["candidate_id"],
                                     (output / "package-output/candidate.pkl").read_bytes(),
                                     (candidate / "components/model").read_bytes(), features, runtime)
            before = [registry.get_attempt(name) for name in ("package", "inference")]
            with self.assertRaises(FileExistsError):
                package_probe(source, candidate, output)
            self.assertEqual([registry.get_attempt(name) for name in ("package", "inference")], before)
        finally:
            registry.close()


if __name__ == "__main__":
    unittest.main()
