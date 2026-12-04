import os
import hashlib
from importlib.metadata import version
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

import lightgbm as lgb
import numpy as np
import pandas as pd

from evaluation.scorer import score
from evaluation.candidate import CandidateFiles
from evaluation.holdout import HoldoutLedger, policy_hash
from evaluation.isolated_holdout import IsolatedHoldoutScoring
from deployment import package, predict
from deployment.provenance import VerifiedDeploymentLedger
from orchestrator.holdout_inference import run
from registry.store import Registry


@unittest.skipUnless(os.environ.get("NUMERAI_TEST_HOSTED") == "1", "Docker integration is opt-in")
class HoldoutIsolationTests(unittest.TestCase):
    def test_feature_only_container_and_separate_scoring(self):
        image = os.environ.get("NUMERAI_TOY_IMAGE", "numerai-toy-runner:local")
        image_id = subprocess.check_output(["docker", "image", "inspect", image, "--format", "{{.Id}}"], text=True).strip()
        features = ["feature_a", "feature_b"]
        x = pd.DataFrame({"feature_a": np.arange(80), "feature_b": np.arange(80)[::-1]})
        parameters = {"objective": "regression", "verbosity": -1, "num_threads": 1, "min_data_in_leaf": 10}
        candidate = lgb.train(parameters, lgb.Dataset(x, label=np.arange(80) / 79), num_boost_round=5)
        baseline = lgb.train(parameters, lgb.Dataset(x, label=np.arange(80)[::-1] / 79), num_boost_round=5)
        data = x.copy()
        data.insert(0, "numerai_ticker", [f"s{i}" for i in range(80)])
        data.insert(0, "date", ["2026-01-01"] * 80)
        data["target_jupiter_60"] = np.arange(80) / 79
        data["private_note"] = "SECRET-HOLDOUT-LABEL"
        runtime = {"python": "3.13", "lightgbm": "4.5.0", "cloudpickle": "3.1.2"}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            registry = Registry(root / "registry.sqlite")
            registry.register_trial("synthetic", {"synthetic": True})
            try:
                with self.assertRaisesRegex(ValueError, "feature-only"):
                    run(registry, "synthetic", "invalid", image_id, root / "invalid", data,
                        candidate.model_to_string().encode(), baseline.model_to_string().encode(),
                        ["target_jupiter_60"], [], runtime)
                unsafe = root / "unsafe"
                (unsafe / "input").mkdir(parents=True)
                (unsafe / "output").mkdir()
                existing = unsafe / "output/predictions.parquet"
                existing.write_bytes(b"preserve")
                with self.assertRaisesRegex(ValueError, "output exists before"):
                    run(registry, "synthetic", "unsafe", image_id, unsafe, data,
                        candidate.model_to_string().encode(), baseline.model_to_string().encode(), features, [], runtime)
                self.assertEqual(existing.read_bytes(), b"preserve")
                with self.assertRaisesRegex(ValueError, "unknown attempt"):
                    registry.get_attempt("holdout-inference:unsafe")
                predictions, evidence = run(registry, "synthetic", "query", image_id, root / "job", data,
                                            candidate.model_to_string().encode(), baseline.model_to_string().encode(),
                                            features, [], runtime)
                staged = pd.read_parquet(root / "job/input/features.parquet")
                self.assertEqual(staged.columns.tolist(), ["date", "numerai_ticker"] + features)
                self.assertTrue(all(b"SECRET-HOLDOUT-LABEL" not in path.read_bytes()
                                    for path in (root / "job/input").iterdir()))
                targets = data[["date", "numerai_ticker", "target_jupiter_60"]].rename(columns={"target_jupiter_60": "target"})
                candidate_predictions = predictions[["date", "numerai_ticker", "candidate"]].rename(columns={"candidate": "prediction"})
                baseline_predictions = predictions[["date", "numerai_ticker", "baseline"]].rename(columns={"baseline": "prediction"})
                metrics = score(targets, candidate_predictions, baseline_predictions, "synthetic-v1")
                self.assertGreater(metrics["mean_difference"], 0.1)
                with self.assertRaisesRegex(ValueError, "key sets"):
                    score(targets, candidate_predictions.iloc[:-1], baseline_predictions, "synthetic-v1")
                self.assertEqual(evidence["runner"]["exit_code"], 0)
            finally:
                try:
                    name = registry.get_attempt("holdout-inference:query")["external_job_id"]
                    subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)
                except ValueError:
                    pass
                registry.close()

    def test_isolated_scoring_is_bound_to_ledger_and_frozen_inputs(self):
        image = os.environ.get("NUMERAI_TOY_IMAGE", "numerai-toy-runner:local")
        image_id = subprocess.check_output(["docker", "image", "inspect", image, "--format", "{{.Id}}"], text=True).strip()
        x = pd.DataFrame({"feature_a": np.arange(80), "feature_b": np.arange(80)[::-1]})
        parameters = {"objective": "regression", "verbosity": -1, "num_threads": 1, "min_data_in_leaf": 10}
        candidate = lgb.train(parameters, lgb.Dataset(x, label=np.arange(80) / 79), num_boost_round=5)
        baseline = lgb.train(parameters, lgb.Dataset(x, label=np.arange(80)[::-1] / 79), num_boost_round=5)
        data = x.copy()
        data.insert(0, "numerai_ticker", [f"s{i}" for i in range(80)])
        data.insert(0, "date", ["2026-01-01"] * 80)
        data["target_jupiter_60"] = np.arange(80) / 79
        dependencies = {"python": "3.13", "lightgbm": "4.5.0", "cloudpickle": "3.1.2",
                        "package_sha256": hashlib.sha256(Path(package.__file__).read_bytes()).hexdigest()}
        components = {"model": candidate.model_to_string().encode(), "inference_code": Path(predict.__file__).read_bytes(),
                      "features": json.dumps({"features": ["feature_a", "feature_b"], "missing_features": []}).encode(),
                      "dependencies": json.dumps(dependencies).encode(),
                      **{name: b'{"mode":"none"}' for name in ("preprocessing", "neutralization", "ensemble")}}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            registry = Registry(root / "registry.sqlite")
            registry.register_trial("synthetic", {"synthetic": True})
            query = None
            try:
                holdout = HoldoutLedger(registry)
                artifacts = {}
                for name, content in components.items():
                    path = root / ("component-" + name)
                    path.write_bytes(content)
                    registry.register_artifact(name, "synthetic", name, path, "research")
                    artifacts[name] = name
                candidate_id = CandidateFiles(registry).register(artifacts)
                dataset = root / "dataset.parquet"
                data.to_parquet(dataset, index=False)
                model = root / "baseline.txt"
                model.write_text(baseline.model_to_string(), encoding="utf-8")
                registry.register_artifact("dataset", "synthetic", "holdout_dataset", dataset, "protected")
                registry.register_artifact("baseline", "synthetic", "baseline_model", model, "research")
                keys = [["2026-01-01", value] for value in sorted(data["numerai_ticker"])]
                coverage = hashlib.sha256(json.dumps(keys, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
                policy = {"min_dates": 1, "min_mean_difference": 0.01, "min_yearly_difference": -0.1,
                          "scorer_version": "synthetic-v1", "numerai_tools_version": version("numerai-tools")}
                cohort = {"start": "2026-01-01", "end": "2026-01-01", "label_start": "2026-01-02",
                          "label_end": "2026-04-01", "target": "target_jupiter_60", "dataset_sha256": hashlib.sha256(dataset.read_bytes()).hexdigest(),
                          "coverage_sha256": coverage, "policy_sha256": policy_hash(policy),
                          "exposure_history_sha256": holdout.exposure_history_hash(), "max_queries": 1}
                holdout.register_cohort("cohort", cohort)
                scoring = IsolatedHoldoutScoring(registry)
                scoring.configure("cohort", "dataset", "baseline")
                scoring.configure_isolation("cohort", image_id)
                query = holdout.reserve("cohort", candidate_id)
                holdout.claim(query, "job")
                review = {"candidate_id": candidate_id, "approved": True, "receipt_sha256": "f" * 64}
                with self.assertRaisesRegex(ValueError, "use score_and_finish_isolated"):
                    scoring.score_and_finish(query, policy, review)
                with self.assertRaisesRegex(ValueError, "policy does not match"):
                    scoring.score_and_finish_isolated(query, dict(policy, min_dates=2), review, root / "inference")
                self.assertIsNone(registry.connection.execute("SELECT 1 FROM holdout_inference_starts WHERE query_id = ?", (query,)).fetchone())
                self.assertEqual(scoring.score_and_finish_isolated(query, policy, review, root / "inference"), "pass")
                scoring.verify(query, candidate_id)
                self.assertEqual(scoring.score_and_finish_isolated(query, policy, review, root / "inference"), "pass")
                attempt = registry.get_attempt("holdout-inference:" + query)
                registry.connection.execute("DELETE FROM holdout_scoring_proofs WHERE query_id = ?", (query,))
                self.assertEqual(scoring.score_and_finish_isolated(query, policy, review, root / "inference"), "pass")
                self.assertEqual(registry.get_attempt("holdout-inference:" + query), attempt)
                registry.connection.execute("DELETE FROM holdout_scoring_proofs WHERE query_id = ?", (query,))
                predictions = root / "inference/output/predictions.parquet"
                original_predictions = predictions.read_bytes()
                changed = pd.read_parquet(predictions)
                changed.loc[0, "candidate"] = 0.123456789
                changed.to_parquet(predictions, index=False)
                with self.assertRaisesRegex(ValueError, "checkpoint differs"):
                    scoring.score_and_finish_isolated(query, policy, review, root / "inference")
                predictions.write_bytes(original_predictions)
                self.assertEqual(scoring.score_and_finish_isolated(query, policy, review, root / "inference"), "pass")
                with self.assertRaisesRegex(ValueError, "independent review evidence is not verified"):
                    VerifiedDeploymentLedger(registry).prepare("request", "model", 1413, candidate_id, query,
                                                               "d" * 64, {"synthetic": True})
                predictions.write_bytes(b"changed")
                with self.assertRaisesRegex(ValueError, "predictions are missing or inconsistent"):
                    scoring.verify(query, candidate_id)
                predictions.write_bytes(original_predictions)
                registry.connection.execute("DELETE FROM holdout_scoring_proofs WHERE query_id = ?", (query,))
                registry.connection.execute("DELETE FROM holdout_inference_checkpoints WHERE query_id = ?", (query,))
                with self.assertRaisesRegex(ValueError, "manual reconciliation"):
                    scoring.score_and_finish_isolated(query, policy, review, root / "inference")
                self.assertEqual(registry.get_attempt("holdout-inference:" + query), attempt)
            finally:
                if query is not None:
                    try:
                        name = registry.get_attempt("holdout-inference:" + query)["external_job_id"]
                        subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)
                    except ValueError:
                        pass
                registry.close()


if __name__ == "__main__":
    unittest.main()
