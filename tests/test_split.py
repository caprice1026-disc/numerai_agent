import unittest

import numpy as np
import pandas as pd

from evaluation.split import split_fold


class SplitTests(unittest.TestCase):
    def setUp(self):
        self.rows = pd.DataFrame({
            "date": ["2020-01-01", "2020-01-01", "2020-01-03", "2020-01-05"],
            "numerai_ticker": ["A", "B", "A", "A"],
            "label_start": ["2020-01-01", "2020-01-01", "2020-01-03", "2020-01-05"],
            "label_end": ["2020-01-02", "2020-01-02", "2020-01-06", "2020-01-06"],
            "label_available_at": ["2020-01-03", "2020-01-03", "2020-01-07", "2020-01-07"],
            "target": [0.1, 0.2, 0.3, 0.4],
        })

    def split(self, rows):
        return split_fold(rows, "2020-01-04", "2020-01-05", "2020-01-05")

    def test_excludes_unavailable_overlapping_label_and_keeps_day_together(self):
        train, validation, manifest = self.split(self.rows)
        self.assertEqual(train["numerai_ticker"].tolist(), ["A", "B"])
        self.assertEqual(len(validation), 1)
        self.assertEqual(manifest["exclusions"]["unavailable"], 1)
        self.assertEqual(manifest["exclusions"]["overlapping_label"], 1)
        self.assertEqual(manifest["excluded_training_dates"][0]["date"], "2020-01-03")
        self.assertEqual(manifest["excluded_training_dates"][0]["reasons"]["unavailable"], 1)
        self.assertEqual(manifest["training_dates"], ["2020-01-01"])
        shuffled = self.rows.sample(frac=1, random_state=42)
        self.assertEqual(self.split(shuffled)[2]["training_key_sha256"], manifest["training_key_sha256"])

    def test_rejects_duplicate_after_date_normalization(self):
        extra = self.rows.iloc[[0]].copy()
        extra["date"] = "2020-01-01T00:00:00Z"
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.split(pd.concat([self.rows, extra]))

    def test_rejects_bad_timing_and_empty_training(self):
        rows = self.rows.copy()
        rows.loc[0, "label_available_at"] = "2019-12-31"
        with self.assertRaises(ValueError):
            self.split(rows)
        rows = self.rows.copy()
        rows["target"] = np.nan
        with self.assertRaisesRegex(ValueError, "empty eligible training"):
            self.split(rows)


if __name__ == "__main__":
    unittest.main()
