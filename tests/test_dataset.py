import hashlib
from pathlib import Path
import tempfile
import unittest

import pandas as pd

from contracts.dataset import load_snapshot


class DatasetTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "snapshot.parquet"
        self.frame = pd.DataFrame({"date": ["2020-01-01", "2020-01-01"],
                                   "numerai_ticker": ["A", "B"],
                                   "target_jupiter_60": [0.1, 0.2],
                                   "feature_a": [1, 2], "feature_b": [3, 4]})

    def write(self):
        self.frame.to_parquet(self.path, index=False)
        return hashlib.sha256(self.path.read_bytes()).hexdigest()

    def test_valid_snapshot(self):
        result = load_snapshot(self.path, self.write(), ["feature_a", "feature_b"], "target_jupiter_60", [])
        self.assertEqual(len(result), 2)

    def test_hash_order_and_key_are_required(self):
        digest = self.write()
        with self.assertRaisesRegex(ValueError, "hash"):
            load_snapshot(self.path, "0" * 64, ["feature_a", "feature_b"], "target_jupiter_60", [])
        with self.assertRaisesRegex(ValueError, "order"):
            load_snapshot(self.path, digest, ["feature_b", "feature_a"], "target_jupiter_60", [])
        self.frame.loc[1, "numerai_ticker"] = "A"
        with self.assertRaisesRegex(ValueError, "duplicate"):
            load_snapshot(self.path, self.write(), ["feature_a", "feature_b"], "target_jupiter_60", [])

    def test_rejects_string_features_and_invalid_dates(self):
        self.frame["feature_a"] = ["a", "b"]
        with self.assertRaisesRegex(ValueError, "numeric"):
            load_snapshot(self.path, self.write(), ["feature_a", "feature_b"], "target_jupiter_60", [])
        self.frame["feature_a"] = [1, 2]
        self.frame.loc[0, "date"] = "invalid"
        with self.assertRaisesRegex(ValueError, "date"):
            load_snapshot(self.path, self.write(), ["feature_a", "feature_b"], "target_jupiter_60", [])

    def test_feature_missing_policy_is_explicit(self):
        self.frame.loc[0, "feature_a"] = None
        digest = self.write()
        with self.assertRaisesRegex(ValueError, "missing"):
            load_snapshot(self.path, digest, ["feature_a", "feature_b"], "target_jupiter_60", [])
        result = load_snapshot(self.path, digest, ["feature_a", "feature_b"], "target_jupiter_60", ["feature_a"])
        self.assertTrue(pd.isna(result.loc[0, "feature_a"]))


if __name__ == "__main__":
    unittest.main()
