import unittest

import pandas as pd

from orchestrator.real_live_probe import validate_predictions


class RealLivePredictionTests(unittest.TestCase):
    def test_requires_exact_tickers_dates_and_matching_ranked_predictions(self):
        live = pd.DataFrame({"numerai_ticker": ["A", "B"], "date": ["2026-12-03"] * 2})
        predictions = pd.DataFrame({"numerai_ticker": ["B", "A"], "date": ["2026-12-03"] * 2,
                                    "prediction": [1.0, 0.5]})
        expected = pd.DataFrame({"numerai_ticker": ["A", "B"], "prediction": [0.5, 1.0]})
        validate_predictions(live, predictions, expected)
        for column, value in (("date", "2026-12-04"), ("numerai_ticker", "C"), ("prediction", float("nan")),
                              ("prediction", 0.0), ("prediction", 0.6)):
            changed = predictions.copy()
            changed.loc[0, column] = value
            with self.subTest(column=column, value=value), self.assertRaises(ValueError):
                validate_predictions(live, changed, expected)


if __name__ == "__main__":
    unittest.main()
