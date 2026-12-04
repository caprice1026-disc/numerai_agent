import unittest

import numpy as np
import pandas as pd

from models.baseline import train_predict


class BaselineTests(unittest.TestCase):
    def setUp(self):
        self.training = pd.DataFrame({"date": ["2020-01-01"] * 50,
                                      "numerai_ticker": [f"ticker-{i}" for i in range(50)],
                                      "feature_a": np.arange(50), "feature_b": np.arange(50)[::-1],
                                      "target_jupiter_60": np.arange(50) / 49})
        self.validation = self.training.drop(columns="target_jupiter_60").copy()
        self.validation["date"] = "2020-02-01"

    def test_repeated_training_is_reproducible(self):
        first, model, metrics = train_predict(self.training, self.validation, ["feature_a", "feature_b"], "target_jupiter_60", 7)
        second, _, _ = train_predict(self.training, self.validation, ["feature_a", "feature_b"], "target_jupiter_60", 7)
        np.testing.assert_array_equal(first["prediction"], second["prediction"])
        self.assertTrue(model.model_to_string())
        self.assertGreater(first["prediction"].nunique(), 1)
        self.assertEqual(metrics["num_boost_round"], 50)
        self.assertGreater(metrics["process_peak_memory_bytes"], 0)
        self.assertGreater(metrics["elapsed_seconds"], 0)

    def test_rejects_feature_order_and_missing_target(self):
        with self.assertRaisesRegex(ValueError, "order"):
            train_predict(self.training, self.validation, ["feature_b", "feature_a"], "target_jupiter_60", 7)
        training = self.training.copy()
        training.loc[0, "target_jupiter_60"] = np.nan
        with self.assertRaisesRegex(ValueError, "finite"):
            train_predict(training, self.validation, ["feature_a", "feature_b"], "target_jupiter_60", 7)
        with self.assertRaisesRegex(ValueError, "precede"):
            train_predict(self.training, self.validation.assign(date="2020-01-01"), ["feature_a", "feature_b"], "target_jupiter_60", 7)


if __name__ == "__main__":
    unittest.main()
