from io import BytesIO
import unittest

import pandas as pd

from orchestrator.prospective_live import _check_predictions, _check_window, _live_features


ROUND = {"date": "2026-12-03", "target": "target_example",
         "openTime": "2026-12-04T12:00:00Z", "closeTime": "2026-12-05T12:00:00Z",
         "scoreTime": "2026-12-10T16:00:00Z", "resolveTime": "2027-03-03T16:00:00Z"}


class ProspectiveLiveTests(unittest.TestCase):
    def test_rejects_time_at_close_even_if_scoring_has_not_started(self):
        _check_window(ROUND, "2026-12-05T11:59:59Z")
        with self.assertRaisesRegex(ValueError, "capture window"):
            _check_window(ROUND, ROUND["closeTime"])

    def test_rejects_non_null_secondary_targets_and_wrong_date(self):
        rows = pd.DataFrame({"numerai_ticker": ["test1"], "date": [ROUND["date"]], "feature_1": [1],
                             "data_type": ["live"], "target_example": [None], "target_other": [0.5]})
        with self.assertRaisesRegex(ValueError, "non-null target"):
            _live_features(rows.to_parquet(index=False), ROUND, ["feature_1"])
        rows["target_other"] = None
        live = _live_features(rows.to_parquet(index=False), ROUND, ["feature_1"])
        self.assertEqual(live.columns.tolist(), ["numerai_ticker", "date", "feature_1"])
        rows["date"] = "2026-12-02"
        with self.assertRaisesRegex(ValueError, "row date"):
            _live_features(rows.to_parquet(index=False), ROUND, ["feature_1"])

    def test_rejects_predictions_for_the_wrong_stock_even_with_same_count(self):
        live = pd.DataFrame({"numerai_ticker": ["test1"], "date": [ROUND["date"]]})
        wrong = live.assign(numerai_ticker="test2", prediction=0.5)
        output = BytesIO()
        wrong.to_csv(output, index=False)
        with self.assertRaisesRegex(ValueError, "prediction keys"):
            _check_predictions(output.getvalue(), live, ROUND)
