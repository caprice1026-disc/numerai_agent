import unittest
import hashlib
from pathlib import Path
import sys
import tempfile

import cloudpickle
import lightgbm
import numpy as np
import pandas as pd

from deployment.predict import make_predict
from deployment.package import package_model
from models.baseline import train_predict


class PredictTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        train = pd.DataFrame({"date": ["2020-01-01"] * 80, "numerai_ticker": [f"s{i}" for i in range(80)],
                              "feature_a": np.arange(80), "feature_b": np.arange(80)[::-1],
                              "target_jupiter_60": np.arange(80) / 79})
        validation = train.drop(columns="target_jupiter_60").copy()
        validation["date"] = "2020-02-01"
        _, cls.model, _ = train_predict(train, validation, ["feature_a", "feature_b"], "target_jupiter_60", 7)
        cls.live = pd.DataFrame({"feature_b": [1., 2., 3.], "feature_a": [3., 2., 1.], "feature_country": ["US", "JP", "GB"]},
                                index=pd.MultiIndex.from_tuples([("2020-02-01", "A"), ("2020-02-01", "B"), ("2020-02-01", "C")]))

    def test_pickle_preserves_index_and_prediction_range(self):
        predict = cloudpickle.loads(cloudpickle.dumps(make_predict(self.model, ["feature_a", "feature_b"], [])))
        result = predict(self.live, pd.DataFrame())
        self.assertTrue(result.index.equals(self.live.index))
        self.assertEqual(result.columns.tolist(), ["prediction"])
        self.assertTrue(result["prediction"].between(0, 1).all())

    def test_rejects_missing_features_bad_index_and_nonfinite_values(self):
        predict = make_predict(self.model, ["feature_a", "feature_b"], [])
        with self.assertRaisesRegex(ValueError, "missing required"):
            predict(self.live.drop(columns="feature_a"), None)
        with self.assertRaisesRegex(ValueError, "unique"):
            predict(pd.concat([self.live, self.live.iloc[:1]]), None)
        invalid = self.live.copy()
        invalid.iloc[0, invalid.columns.get_loc("feature_a")] = np.inf
        with self.assertRaisesRegex(ValueError, "invalid values"):
            predict(invalid, None)
        with self.assertRaisesRegex(ValueError, "order"):
            make_predict(self.model, ["feature_b", "feature_a"], [])

    def test_package_uses_fixed_runtime_and_model_hash(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            model_path = path / "model.txt"
            self.model.save_model(str(model_path))
            digest = hashlib.sha256(model_path.read_bytes()).hexdigest()
            runtime = {"python": f"{sys.version_info.major}.{sys.version_info.minor}",
                       "lightgbm": lightgbm.__version__, "cloudpickle": cloudpickle.__version__}
            output = path / "predict.pkl"
            manifest = package_model(model_path, digest, ["feature_a", "feature_b"], [], output, runtime)
            self.assertEqual(manifest["package_sha256"], hashlib.sha256(output.read_bytes()).hexdigest())
            predict = cloudpickle.loads(output.read_bytes())
            self.assertTrue(predict(self.live, None).index.equals(self.live.index))
            with self.assertRaisesRegex(ValueError, "model hash"):
                package_model(model_path, "0" * 64, ["feature_a", "feature_b"], [], output, runtime)
            with self.assertRaisesRegex(ValueError, "runtime"):
                package_model(model_path, digest, ["feature_a", "feature_b"], [], output, dict(runtime, python="0.0"))


if __name__ == "__main__":
    unittest.main()
