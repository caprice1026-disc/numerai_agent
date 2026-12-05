from datetime import datetime, timedelta, timezone
import hashlib
from importlib.metadata import version
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import cloudpickle
import lightgbm
import numpy as np
import pandas as pd

from deployment import package, predict
from deployment.ledger import DeploymentLedger
from deployment.provenance import CandidatePackages, VerifiedDeploymentLedger
from evaluation.candidate import CandidateFiles
from evaluation.holdout import HoldoutLedger, policy_hash
from evaluation.holdout_scoring import HoldoutScoring
from models.baseline import train_predict
from registry.store import Registry


LABEL_RELEASE = {"available_at": "2021-04-01T00:00:00+00:00", "evidence_sha256": "f" * 64}


class SyntheticVerifiedDeploymentLedger(VerifiedDeploymentLedger):
    """採点・成果物の照合を合成レビューで試す。実提出には使わない。"""

    def __init__(self, registry):
        super().__init__(registry)
        self.scoring = HoldoutScoring(registry)

    def _check_holdout(self, candidate_id, query_id):
        with patch("deployment.provenance.verify_metrics", autospec=True):
            super()._check_holdout(candidate_id, query_id)

    def _check_review(self, candidate_id, query_id):
        pass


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
        reversed_train = train.copy()
        reversed_train["target_jupiter_60"] = 1.0 - reversed_train["target_jupiter_60"]
        _, self.baseline_model, _ = train_predict(reversed_train, validation, ["feature_a", "feature_b"], "target_jupiter_60", 7)
        self.train = train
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

    def register_holdout_inputs(self):
        dataset = self.root / "holdout.parquet"
        self.train.to_parquet(dataset, index=False)
        self.registry.register_artifact("dataset", "trial", "holdout_dataset", dataset, "protected")
        baseline_path = self.root / "baseline-model"
        self.baseline_model.save_model(str(baseline_path))
        self.registry.register_artifact("baseline", "trial", "baseline_model", baseline_path, "research")
        keys = [["2020-01-01", value] for value in sorted(self.train["numerai_ticker"])]
        key_hash = hashlib.sha256(json.dumps(keys, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
        policy = {"min_dates": 1, "min_mean_difference": -0.1, "min_yearly_difference": -0.1,
                  "scorer_version": "v1", "numerai_tools_version": version("numerai-tools")}
        cohort = {"start": "2020-01-01", "end": "2020-12-31", "label_start": "2020-01-02",
                  "label_end": "2021-03-31", "target": "target_jupiter_60", "dataset_sha256": hashlib.sha256(dataset.read_bytes()).hexdigest(),
                  "coverage_sha256": key_hash, "policy_sha256": policy_hash(policy),
                  "exposure_history_sha256": self.holdout.exposure_history_hash(), "max_queries": 1}
        self.holdout.register_cohort("cohort", cohort)
        return policy, dataset, baseline_path

    def pass_holdout(self):
        policy, _, _ = self.register_holdout_inputs()
        scoring = HoldoutScoring(self.registry)
        scoring.configure("cohort", "dataset", "baseline", label_release=LABEL_RELEASE)
        query = self.holdout.reserve("cohort", self.candidate)
        self.holdout.claim(query, "job")
        review = {"candidate_id": self.candidate, "approved": True, "receipt_sha256": "f" * 64}
        self.assertEqual(scoring.score_and_finish(query, policy, review), "pass")
        self.assertEqual(scoring.score_and_finish(query, policy, review), "pass")
        self.assertGreater(self.holdout.get_protected_receipt(query)["metrics"]["mean_difference"], 0.1)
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
        with self.assertRaisesRegex(ValueError, "independent review evidence is not verified"):
            VerifiedDeploymentLedger(self.registry).prepare("unreviewed", "model", 1413, self.candidate, query,
                                                            result["package_sha256"], {"runtime": "test"})
        ledger = SyntheticVerifiedDeploymentLedger(self.registry)
        with self.assertRaisesRegex(ValueError, "not bound"):
            ledger.prepare("bad", "model", 1413, self.candidate, query, "d" * 64, {"runtime": "test"})
        ledger.prepare("request", "model", 1413, self.candidate, query, result["package_sha256"], {"runtime": "test"})
        dataset = self.root / "holdout.parquet"
        original_dataset = dataset.read_bytes()
        dataset.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "holdout artifact hash mismatch"):
            ledger.claim_send("request")
        dataset.write_bytes(original_dataset)
        baseline = self.root / "baseline-model"
        original_baseline = baseline.read_bytes()
        baseline.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "holdout artifact hash mismatch"):
            ledger.claim_send("request")
        baseline.write_bytes(original_baseline)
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

    def test_missing_scoring_proof_and_late_input_binding_are_rejected(self):
        result = self.build()
        query = self.pass_holdout()
        self.registry.connection.execute("DELETE FROM holdout_scoring_proofs WHERE query_id = ?", (query,))
        with self.assertRaisesRegex(ValueError, "scoring proof"):
            SyntheticVerifiedDeploymentLedger(self.registry).prepare("request", "model", 1413, self.candidate, query,
                                                                     result["package_sha256"], {"runtime": "test"})
        self.registry.connection.execute("DELETE FROM holdout_scoring_inputs WHERE cohort_id = ?", ("cohort",))
        with self.assertRaisesRegex(ValueError, "before any query"):
            HoldoutScoring(self.registry).configure("cohort", "dataset", "baseline", label_release=LABEL_RELEASE)

    def test_label_release_keeps_the_protected_dataset_unopened_until_the_bound_time(self):
        _, dataset, baseline = self.register_holdout_inputs()
        available = datetime(2030, 4, 1, tzinfo=timezone.utc)
        release = dict(LABEL_RELEASE, available_at=available.isoformat())
        scoring = HoldoutScoring(self.registry)
        real_open = Path.open
        blocked_paths = {dataset}

        def refuse_artifact_open(path, *args, **kwargs):
            if path in blocked_paths:
                raise AssertionError("holdout input opened before label release")
            return real_open(path, *args, **kwargs)

        with (patch("evaluation.holdout_release._utc_now", return_value=available - timedelta(microseconds=1)),
              patch.object(Path, "open", refuse_artifact_open)):
            with patch.object(scoring, "_artifact", wraps=scoring._artifact) as artifacts:
                scoring.configure("cohort", "dataset", "baseline", label_release=release)
                self.assertNotIn("dataset", [call.args[0] for call in artifacts.call_args_list])
            blocked_paths.add(baseline)
            with patch.object(scoring, "_artifact", side_effect=AssertionError("holdout artifact read before release")):
                with self.assertRaisesRegex(ValueError, "release|available"):
                    scoring._inputs("cohort")
        with patch("evaluation.holdout_release._utc_now", return_value=available):
            inputs, dataset_bytes, baseline_bytes = scoring._inputs("cohort")
        self.assertEqual(inputs["label_release"], release)
        self.assertEqual(dataset_bytes, dataset.read_bytes())
        self.assertEqual(baseline_bytes, baseline.read_bytes())

    def test_unverified_exposure_history_blocks_scoring_and_verification_before_reading_inputs(self):
        query = self.pass_holdout()
        receipt = self.holdout.get_protected_receipt(query)
        self.registry.connection.execute(
            "UPDATE holdout_history_snapshots SET snapshot = '{}' WHERE sha256 = ?",
            (receipt["cohort"]["exposure_history_sha256"],),
        )
        scoring = HoldoutScoring(self.registry)
        with patch.object(scoring, "_artifact", side_effect=AssertionError("artifact read before exposure check")):
            with self.assertRaisesRegex(ValueError, "exposure history is unverified"):
                scoring.score_and_finish(query, receipt["policy"], receipt["review"])
            with self.assertRaisesRegex(ValueError, "exposure history is unverified"):
                scoring.verify(query, self.candidate)
        self.assertEqual(self.holdout.get_protected_receipt(query), receipt)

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
