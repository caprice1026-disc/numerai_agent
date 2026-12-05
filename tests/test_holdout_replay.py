import hashlib
import json
import unittest

import pandas as pd

from evaluation.holdout_replay import _check_metrics, _replay_metrics


TARGET = "target_fixture"
SCORER_VERSION = "replay-fixture-v1"


class HoldoutReplayTests(unittest.TestCase):
    def setUp(self):
        self.dataset = pd.DataFrame({"date": ["2023-12-29"] * 2 + ["2024-01-02"] * 2,
                                     "numerai_ticker": ["A", "Z", "A", "Z"],
                                     TARGET: [0.0, 1.0, 1.0, 0.0]})
        self.predictions = pd.DataFrame({"date": ["2024-01-02"] * 2 + ["2023-12-29"] * 2,
                                         "numerai_ticker": ["Z", "A", "Z", "A"],
                                         "candidate": [0.8, 0.2, 0.9, 0.1],
                                         "baseline": [0.2, 0.8, 0.1, 0.9]})

    def replay(self, predictions):
        return _replay_metrics(self.dataset.to_parquet(index=False), predictions.to_parquet(index=False),
                               TARGET, SCORER_VERSION)

    def test_replay_aligns_reverse_ordered_predictions_by_date_and_ticker(self):
        metrics = self.replay(self.predictions)
        self.assertEqual(metrics, self.replay(self.predictions.sort_values(["date", "numerai_ticker"])))
        self.assertEqual(metrics["spec_version"], SCORER_VERSION)
        keys = b'[["2023-12-29","A"],["2023-12-29","Z"],["2024-01-02","A"],["2024-01-02","Z"]]'
        self.assertEqual(metrics["key_sha256"], hashlib.sha256(keys).hexdigest())
        first, second = metrics["daily"]
        for daily, day, candidate in ((first, "2023-12-29", 1.0), (second, "2024-01-02", -1.0)):
            with self.subTest(day=day):
                self.assertEqual((daily["date"], daily["count"]), (day, 2))
                self.assertAlmostEqual(daily["candidate"], candidate)
                self.assertAlmostEqual(daily["baseline"], -candidate)
                self.assertAlmostEqual(daily["difference"], 2 * candidate)
        self.assertAlmostEqual(metrics["mean_difference"], 0.0)
        self.assertAlmostEqual(metrics["yearly_mean_difference"]["2023"], 2.0)
        self.assertAlmostEqual(metrics["yearly_mean_difference"]["2024"], -2.0)

    def test_metrics_check_rejects_different_values_and_numeric_representations(self):
        replayed = self.replay(self.predictions)
        recorded = json.loads(json.dumps(replayed, sort_keys=True))
        _check_metrics(replayed, recorded)
        wrong_count_type = [dict(recorded["daily"][0], count=2.0), recorded["daily"][1]]
        wrong_metrics = (dict(recorded, mean_difference=0.125), dict(recorded, daily=wrong_count_type))
        for wrong in wrong_metrics:
            with self.assertRaisesRegex(ValueError, "isolated holdout metrics differ from replayed predictions"):
                _check_metrics(replayed, wrong)

    def test_replay_rejects_missing_rows_and_nonfinite_predictions(self):
        with self.assertRaisesRegex(ValueError, "key sets must match exactly"):
            self.replay(self.predictions.iloc[:-1])
        nonfinite = self.predictions.copy()
        nonfinite.loc[0, "candidate"] = float("inf")
        with self.assertRaisesRegex(ValueError, "values must be finite"):
            self.replay(nonfinite)
