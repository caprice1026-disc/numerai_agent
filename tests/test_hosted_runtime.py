import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import uuid

import pandas as pd

from orchestrator.container_runner import execute
from evaluation.holdout import COMPONENTS, HoldoutLedger, policy_hash
from evaluation.scorer import score
from registry.store import Registry


@unittest.skipUnless(os.environ.get("NUMERAI_TEST_HOSTED") == "1", "Numerai runtime integration is opt-in")
class HostedRuntimeTests(unittest.TestCase):
    def test_official_predict_script_with_local_feature_only_data(self):
        image = os.environ.get("NUMERAI_HOSTED_IMAGE", "numerai-predict-local:phase7")
        deployment = Path(__file__).resolve().parent.parent / "deployment"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            builder = '''
import hashlib
from pathlib import Path
import cloudpickle
import lightgbm as lgb
import numpy as np
import pandas as pd
from deployment.package import package_model

work = Path('/work')
features = ['feature_a', 'feature_b']
train = pd.DataFrame({'feature_a': np.arange(80), 'feature_b': np.arange(80)[::-1]})
model = lgb.train({'objective': 'regression', 'verbosity': -1, 'num_threads': 1, 'min_data_in_leaf': 10},
                  lgb.Dataset(train, label=np.arange(80) / 79), num_boost_round=5)
model_path = work / 'model.txt'
model.save_model(str(model_path))
digest = hashlib.sha256(model_path.read_bytes()).hexdigest()
runtime = {'python': '3.13', 'lightgbm': '4.5.0', 'cloudpickle': '3.1.2'}
package_model(model_path, digest, features, [], work / 'predict.pkl', runtime)
live = pd.DataFrame({'numerai_ticker': ['A', 'B', 'C'], 'date': ['2026-01-01'] * 3,
                     'feature_a': [10, 40, 70], 'feature_b': [70, 40, 10]})
live.to_parquet(work / 'live.parquet')
live[['numerai_ticker', 'date']].to_parquet(work / 'benchmark.parquet')
'''
            common = ["docker", "run", "--rm", "--network", "none", "--read-only", "--cap-drop", "ALL",
                      "--security-opt", "no-new-privileges", "--memory", "4g", "--cpus", "1", "--user", "65534:65534",
                      "--tmpfs", "/tmp:rw,nosuid,nodev,size=64m"]
            subprocess.run(common + ["--mount", f"type=bind,source={deployment},target=/module/deployment,readonly",
                                     "--mount", f"type=bind,source={root},target=/work", "-e", "PYTHONPATH=/module",
                                     "--entrypoint", "python", image, "-c", builder], check=True, capture_output=True, timeout=120)
            input_dir, output_dir = root / "input", root / "output"
            input_dir.mkdir()
            output_dir.mkdir()
            for name in ("predict.pkl", "live.parquet", "benchmark.parquet"):
                shutil.copy2(root / name, input_dir / name)
            image_id = subprocess.check_output(["docker", "image", "inspect", image, "--format", "{{.Id}}"], text=True).strip()
            name = "numerai-hosted-test-" + uuid.uuid4().hex
            registry = Registry(root / "registry.sqlite")
            try:
                registry.register_trial("synthetic", {"test": True})
                registry.reserve_attempt("inference", "request", "synthetic", "inference", name)
                result = execute(registry, "inference", image_id, input_dir, output_dir,
                                 ["--model", "/input/predict.pkl", "--dataset", "/input/live.parquet",
                                  "--benchmarks", "/input/benchmark.parquet", "--output_dir", "/output"],
                                 1, 4096, 90, enforce_deadline=True, trusted_image_ids=[image_id])
                if result["exit_code"] != 0:
                    logs = subprocess.run(["docker", "logs", name], capture_output=True, text=True, errors="replace", check=False)
                    self.fail(f"official runtime failed: {logs.stdout}\n{logs.stderr}")
            finally:
                registry.close()
                subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)
            outputs = list(output_dir.glob("live_predictions-*.csv"))
            self.assertEqual(len(outputs), 1)
            result = pd.read_csv(outputs[0])
            self.assertEqual(result["numerai_ticker"].tolist(), ["A", "B", "C"])
            self.assertTrue(result["prediction"].between(0, 1).all())
            keys = {"date": ["2026-01-01"] * 3, "numerai_ticker": ["A", "B", "C"]}
            targets = pd.DataFrame({**keys, "target": [0.0, 0.5, 1.0]})
            baseline = pd.DataFrame({**keys, "prediction": [1.0, 0.5, 0.0]})
            candidate = result[["date", "numerai_ticker", "prediction"]]
            metrics = score(targets, candidate, baseline, "synthetic-v1")
            registry = Registry(root / "registry.sqlite")
            try:
                holdout = HoldoutLedger(registry)
                candidate_id = holdout.register_candidate(dict.fromkeys(COMPONENTS, "a" * 64))
                policy = {"min_dates": 1, "min_mean_difference": 0.0, "min_yearly_difference": 0.0,
                          "scorer_version": "synthetic-v1", "numerai_tools_version": metrics["numerai_tools_version"]}
                cohort = {"start": "2026-01-01", "end": "2026-01-01", "label_start": "2026-01-02",
                          "label_end": "2026-04-01", "target": "target_jupiter_60", "dataset_sha256": "b" * 64,
                          "coverage_sha256": metrics["key_sha256"], "policy_sha256": policy_hash(policy),
                          "exposure_history_sha256": holdout.exposure_history_hash(), "max_queries": 1}
                holdout.register_cohort("synthetic-holdout", cohort)
                query = holdout.reserve("synthetic-holdout", candidate_id)
                self.assertTrue(holdout.claim(query, "synthetic-score-job"))
                review = {"candidate_id": candidate_id, "approved": True, "receipt_sha256": "c" * 64}
                self.assertEqual(holdout.finish(query, policy, review, metrics), "pass")
            finally:
                registry.close()


if __name__ == "__main__":
    unittest.main()
