import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import lightgbm as lgb
import numpy as np
import pandas as pd

from evaluation.scorer import score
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


if __name__ == "__main__":
    unittest.main()
