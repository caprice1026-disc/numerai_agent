import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from deployment.probe_binding import MODULES, bind, inspect_probe
from deployment.provenance import CandidatePackages
from evaluation.candidate import CandidateFiles
from evaluation.holdout import COMPONENTS, HoldoutLedger, freeze_candidate
from orchestrator.real_candidate_package_probe import ROOT, TRAINING_IMAGE, WORKER, _write_inputs
from registry.store import Registry


class ProbeBindingTests(unittest.TestCase):
    def test_unverified_legacy_origin_and_missing_probe_evidence_are_rejected(self):
        temp_root = Path(tempfile.gettempdir()).resolve()
        with tempfile.TemporaryDirectory(dir=temp_root) as temporary:
            root = Path(temporary)
            self.assertEqual(root.resolve().parent, temp_root)
            registry = Registry(root / "registry.sqlite")
            try:
                registry.register_trial("trial", {"synthetic": True})
                HoldoutLedger(registry)
                artifacts = {}
                for name in COMPONENTS:
                    path = root / name
                    path.write_bytes(name.encode())
                    registry.register_artifact(name, "trial", name, path, "research")
                    artifacts[name] = name
                candidate = CandidateFiles(registry).register(artifacts)
                payload = root / "package.pkl"
                payload.write_bytes(b"package")
                digest = hashlib.sha256(payload.read_bytes()).hexdigest()
                registry.register_artifact("package", "trial", "submission_package", payload, "research")
                packages = CandidatePackages(registry)
                registry.connection.execute("INSERT INTO candidate_packages VALUES (?, ?, ?, ?)", (candidate, "package", digest, "time"))
                with self.assertRaisesRegex(ValueError, "origin evidence"):
                    packages.verify(candidate, digest, registry)
                registry.connection.execute("INSERT INTO candidate_package_origins VALUES (?, ?, 'probe')", (candidate, digest))
                with self.assertRaisesRegex(ValueError, "origin evidence"):
                    packages.verify(candidate, digest, registry)
            finally:
                registry.close()

    def test_changed_model_or_worker_is_rejected_before_job_lookup(self):
        runtime = {"python": "3.13", "lightgbm": "4.5.0", "cloudpickle": "3.1.2",
                   "package_sha256": hashlib.sha256((ROOT / "deployment/package.py").read_bytes()).hexdigest()}
        contents = {"model": b"synthetic model", "inference_code": (ROOT / "deployment/predict.py").read_bytes(),
                    "features": json.dumps({"features": ["feature_a"], "missing_features": []}).encode(),
                    "dependencies": json.dumps(runtime).encode(),
                    **{name: b'{"mode":"none"}' for name in ("preprocessing", "neutralization", "ensemble")}}
        candidate = freeze_candidate({name: hashlib.sha256(content).hexdigest() for name, content in contents.items()})
        temp_root = Path(tempfile.gettempdir()).resolve()
        with tempfile.TemporaryDirectory(dir=temp_root) as temporary:
            root = Path(temporary)
            self.assertEqual(root.resolve().parent, temp_root)
            files = {"worker.py": WORKER.encode(), "settings.json": json.dumps({"candidate_id": candidate}, sort_keys=True).encode(),
                     **{"components/" + name: content for name, content in contents.items()},
                     **{name: (ROOT / name).read_bytes() for name in MODULES}}
            _write_inputs(root / "package-input", files)
            (root / "package-output").mkdir()
            for name in ("worker.py", "components/model"):
                path = root / "package-input" / name
                original = path.read_bytes()
                path.write_bytes(b"changed")
                with self.assertRaisesRegex(ValueError, "input differs"):
                    inspect_probe(candidate, contents, root)
                path.write_bytes(original)
            package = b"synthetic package"
            (root / "package-output/candidate.pkl").write_bytes(package)
            features = json.loads(contents["features"])
            report = {"candidate_id": candidate, "package_sha256": hashlib.sha256(package).hexdigest(),
                      "model_sha256": hashlib.sha256(contents["model"]).hexdigest(), **features,
                      "runtime": {name: runtime[name] for name in ("python", "lightgbm", "cloudpickle")}}
            (root / "package-output/package.json").write_text(json.dumps(report), encoding="utf-8")
            source = Registry(root / "registry.sqlite")
            try:
                source.register_trial("package-probe", {"candidate_id": candidate, "training_image": TRAINING_IMAGE})
                source.transition("package-probe", "start", "running", {})
                source.reserve_attempt("package", "package", "package-probe", "package", "synthetic-job")
                source.transition("package-probe", "complete", "succeeded", {})
            finally:
                source.close()
            with patch("deployment.probe_binding.execute") as execute:
                with self.assertRaisesRegex(ValueError, "not the expected completed run"):
                    inspect_probe(candidate, contents, root)
                execute.assert_not_called()
            legacy = b"exact frozen holdout fixture"
            holdout = root / "package-input/evaluation/holdout.py"
            worker = root / "package-input/worker.py"
            with (
                patch("deployment.probe_binding._FROZEN_HOLDOUT_SHA256", hashlib.sha256(legacy).hexdigest()),
                patch("deployment.probe_binding.execute") as execute,
            ):
                holdout.write_bytes(legacy + b"\n")
                with self.assertRaisesRegex(ValueError, "input differs"):
                    inspect_probe(candidate, contents, root)
                holdout.write_bytes(legacy)
                worker.write_bytes(legacy)
                with self.assertRaisesRegex(ValueError, "input differs"):
                    inspect_probe(candidate, contents, root)
                worker.write_bytes(files["worker.py"])
                with self.assertRaisesRegex(ValueError, "not the expected completed run"):
                    inspect_probe(candidate, contents, root)
                execute.assert_not_called()


@unittest.skipUnless(os.environ.get("NUMERAI_TEST_REAL") == "1", "local real-data artifacts and Docker are opt-in")
class RealProbeBindingTests(unittest.TestCase):
    def test_existing_binding_is_idempotent_and_verifiable(self):
        candidate = ROOT / "runs/real-frozen-baseline-20261205"
        probe = ROOT / "runs/real-candidate-package-20261205-v3"
        if not candidate.is_dir() or not probe.is_dir():
            self.skipTest("local real candidate or package probe is unavailable")
        registry = Registry(candidate / "registry.sqlite")
        try:
            candidate_id = registry.connection.execute("SELECT candidate_id FROM holdout_candidates").fetchone()[0]
            source_hash = hashlib.sha256((probe / "registry.sqlite").read_bytes()).hexdigest()
            attempt_before = Registry.__new__(Registry)
            attempt_before.connection = sqlite3.connect((probe / "registry.sqlite").resolve().as_uri() + "?mode=ro", uri=True)
            try:
                original = attempt_before.get_attempt("package")
            finally:
                attempt_before.close()
            first = bind(registry, candidate_id, probe, "real-candidate-package", "real-baseline")
            packages = CandidatePackages(registry)
            registry.connection.execute("BEGIN IMMEDIATE")
            try:
                packages.verify(candidate_id, first, registry)
                self.assertTrue(registry.connection.in_transaction)
            finally:
                registry.connection.execute("ROLLBACK")
            self.assertEqual(bind(registry, candidate_id, probe, "real-candidate-package", "real-baseline"), first)
            self.assertEqual(hashlib.sha256((probe / "registry.sqlite").read_bytes()).hexdigest(), source_hash)
            temp_root = Path(tempfile.gettempdir()).resolve()
            with tempfile.TemporaryDirectory(dir=temp_root) as temporary:
                copied_probe = Path(temporary)
                self.assertEqual(copied_probe.resolve().parent, temp_root)
                shutil.copytree(probe / "package-input", copied_probe / "package-input")
                shutil.copytree(probe / "package-output", copied_probe / "package-output")
                report_path = copied_probe / "package-output/package.json"
                report = json.loads(report_path.read_text(encoding="utf-8"))
                report["model_sha256"] = "0" * 64
                report_path.write_text(json.dumps(report), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "report mismatch"):
                    inspect_probe(candidate_id, CandidateFiles(registry).read(candidate_id), copied_probe)
            source = Registry.__new__(Registry)
            source.connection = sqlite3.connect((probe / "registry.sqlite").resolve().as_uri() + "?mode=ro", uri=True)
            try:
                self.assertEqual(source.get_attempt("package"), original)
            finally:
                source.close()
            with tempfile.TemporaryDirectory(dir=temp_root) as temporary:
                copied = Path(temporary) / "candidate.sqlite"
                self.assertEqual(copied.parent.resolve().parent, temp_root)
                backup = sqlite3.connect(copied)
                try:
                    registry.connection.backup(backup)
                finally:
                    backup.close()
                isolated = Registry(copied)
                try:
                    isolated.connection.execute("DELETE FROM candidate_package_probes WHERE candidate_id = ? AND sha256 = ?",
                                                (candidate_id, first))
                    with self.assertRaisesRegex(ValueError, "origin evidence"):
                        CandidatePackages(isolated).verify(candidate_id, first, isolated)
                finally:
                    isolated.close()
        finally:
            registry.close()


if __name__ == "__main__":
    unittest.main()
