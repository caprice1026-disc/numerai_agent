import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

import cloudpickle
import lightgbm
import numpy as np
import pandas as pd

from deployment import package, predict
from deployment.ledger import DeploymentLedger
from deployment.provenance import CandidatePackages, VerifiedDeploymentLedger
from evaluation.candidate import CandidateFiles
from evaluation.holdout import HoldoutLedger, policy_hash
from models.baseline import train_predict
from registry.store import Registry


class CandidateProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.registry = Registry(self.root / "db.sqlite")
        self.addCleanup(self.registry.close)
        self.registry.register_trial("trial", {"kind": "synthetic"})
        self.holdout = HoldoutLedger(self.registry)
        self.files = CandidateFiles(self.registry)
        train = pd.DataFrame({"date": ["2020-01-01"] * 80, "numerai_ticker": [f"s{i}" for i in range(80)],
                              "feature_a": np.arange(80), "feature_b": np.arange(80)[::-1],
                              "target_jupiter_60": np.arange(80) / 79})
        validation = train.drop(columns="target_jupiter_60").copy()
        validation["date"] = "2020-02-01"
        _, model, _ = train_predict(train, validation, ["feature_a", "feature_b"], "target_jupiter_60", 7)
        model_path = self.root / "model"
        model.save_model(str(model_path))
        runtime = {"python": f"{sys.version_info.major}.{sys.version_info.minor}",
                   "lightgbm": lightgbm.__version__, "cloudpickle": cloudpickle.__version__,
                   "package_sha256": hashlib.sha256(Path(package.__file__).read_bytes()).hexdigest()}
        self.contents = {"model": model_path.read_bytes(), "inference_code": Path(predict.__file__).read_bytes(),
                         "features": json.dumps({"features": ["feature_a", "feature_b"], "missing_features": []}).encode(),
                         "dependencies": json.dumps(runtime).encode(),
                         **{name: b'{"mode":"none"}' for name in ("preprocessing", "neutralization", "ensemble")}}
        self.artifacts = self.make_artifacts("first", self.contents)
        self.candidate = self.files.register(self.artifacts)
        self.packages = CandidatePackages(self.registry)

    def make_artifacts(self, prefix, contents):
        artifacts = {}
        for name, content in contents.items():
            artifact_id = prefix + "-" + name
            path = self.root / artifact_id
            path.write_bytes(content)
            self.registry.register_artifact(artifact_id, "trial", name, path, "research")
            artifacts[name] = artifact_id
        return artifacts

    def pass_holdout(self):
        policy = {"min_dates": 1, "min_mean_difference": 0.01, "min_yearly_difference": -0.1,
                  "scorer_version": "v1", "numerai_tools_version": "0.4.3"}
        cohort = {"start": "2020-01-01", "end": "2020-12-31", "label_start": "2020-01-02",
                  "label_end": "2021-03-31", "target": "target_jupiter_60", "dataset_sha256": "b" * 64,
                  "coverage_sha256": "c" * 64, "policy_sha256": policy_hash(policy),
                  "exposure_history_sha256": self.holdout.exposure_history_hash(), "max_queries": 1}
        self.holdout.register_cohort("cohort", cohort)
        query = self.holdout.reserve("cohort", self.candidate)
        self.holdout.claim(query, "job")
        review = {"candidate_id": self.candidate, "approved": True, "receipt_sha256": "f" * 64}
        metrics = {"key_sha256": "c" * 64, "spec_version": "v1", "numerai_tools_version": "0.4.3",
                   "daily": [{"date": "2020-04-01", "count": 3, "candidate": 0.2, "baseline": 0.1, "difference": 0.1}],
                   "mean_difference": 0.1, "yearly_mean_difference": {"2020": 0.1}}
        self.holdout.finish(query, policy, review, metrics)
        return query

    def build(self):
        return self.packages.build(self.candidate, self.root / "predict.pkl", "package", "trial", self.registry)

    def test_build_prepare_and_recheck_files_before_claim(self):
        self.assertEqual(self.files.register(self.artifacts), self.candidate)
        self.assertEqual(self.files.read(self.candidate), self.contents)
        result = self.build()
        payload = (self.root / "predict.pkl").read_bytes()
        function = cloudpickle.loads(payload)
        live = pd.DataFrame({"feature_a": [1., 2.], "feature_b": [2., 1.]}, index=["A", "B"])
        self.assertEqual(function(live, None).index.tolist(), ["A", "B"])
        query = self.pass_holdout()
        with self.assertRaisesRegex(ValueError, "provenance is unverified"):
            DeploymentLedger(self.registry).prepare("legacy", "model", 1413, self.candidate, query,
                                                    result["package_sha256"], {"runtime": "test"})
        ledger = VerifiedDeploymentLedger(self.registry)
        with self.assertRaisesRegex(ValueError, "not bound"):
            ledger.prepare("bad", "model", 1413, self.candidate, query, "d" * 64, {"runtime": "test"})
        ledger.prepare("request", "model", 1413, self.candidate, query, result["package_sha256"], {"runtime": "test"})
        (self.root / "first-model").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "component hash mismatch"):
            ledger.claim_send("request")
        (self.root / "first-model").write_bytes(self.contents["model"])
        (self.root / "predict.pkl").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "package artifact hash mismatch"):
            ledger.claim_send("request")
        self.assertEqual(ledger.get_request("request")["state"], "prepared")
        (self.root / "predict.pkl").write_bytes(payload)
        self.assertTrue(ledger.claim_send("request"))
        self.assertFalse(ledger.claim_send("request"))

    def test_rejects_unbound_candidate_and_mismatched_component_kind(self):
        legacy = self.holdout.register_candidate(dict.fromkeys(self.contents, "a" * 64))
        with self.assertRaisesRegex(ValueError, "complete artifact bindings"):
            self.files.read(legacy)
        with self.assertRaisesRegex(ValueError, "expected kind"):
            self.files.register(dict(self.artifacts, features=self.artifacts["model"]))

    def test_rejects_reordered_features_and_different_code(self):
        contents = dict(self.contents, features=json.dumps({"features": ["feature_b", "feature_a"], "missing_features": []}).encode())
        candidate = self.files.register(self.make_artifacts("second", contents))
        with self.assertRaisesRegex(ValueError, "feature order"):
            self.packages.build(candidate, self.root / "other.pkl", "other", "trial", self.registry)
        contents = dict(self.contents, inference_code=b"different code")
        candidate = self.files.register(self.make_artifacts("third", contents))
        with self.assertRaisesRegex(ValueError, "inference code"):
            self.packages.build(candidate, self.root / "other.pkl", "other", "trial", self.registry)


if __name__ == "__main__":
    unittest.main()
