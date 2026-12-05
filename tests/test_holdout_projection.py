import hashlib
from io import BytesIO
import unittest
from unittest.mock import Mock, patch

import pandas as pd
from pyarrow.parquet import ParquetFile

from evaluation.holdout_projection import load_features, load_targets, verify_predictions
from evaluation.scorer import KEYS


TARGET = "target_fixture"
FEATURES = ["feature_b", "feature_a"]


class HoldoutProjectionTests(unittest.TestCase):
    def setUp(self):
        self.data = pd.DataFrame({"date": ["2027-02-02", "2027-02-01", "2027-02-01"],
                                  "numerai_ticker": ["B", "株", "A"], "feature_a": [0.3, 0.2, 0.1],
                                  TARGET: [0.0, 1.0, 0.5], "feature_b": [0.0, 0.3, 0.2], "target_other": [0.5, 0.5, 0.5]})
        self.dataset = self.data.to_parquet(index=False)
        canonical = '[["2027-02-01","A"],["2027-02-01","株"],["2027-02-02","B"]]'.encode("utf-8")
        self.cohort = {"start": "2027-02-01", "end": "2027-02-02", "target": TARGET,
                       "coverage_sha256": hashlib.sha256(canonical).hexdigest()}

    def test_loads_only_requested_columns_and_preserves_feature_order(self):
        actual = ParquetFile(BytesIO(self.dataset))
        spy = Mock(schema_arrow=actual.schema_arrow, read=Mock(wraps=actual.read))
        with patch("evaluation.holdout_projection.ParquetFile", return_value=spy):
            parquet, features, keys = load_features(self.dataset, FEATURES, self.cohort)
        self.assertIs(parquet, spy)
        spy.read.assert_called_once_with(columns=KEYS + FEATURES)
        self.assertEqual(list(features.columns), KEYS + FEATURES)
        self.assertEqual(list(keys), [(pd.Timestamp("2027-02-01"), "A"), (pd.Timestamp("2027-02-01"), "株"),
                                      (pd.Timestamp("2027-02-02"), "B")])
        spy.read.reset_mock()
        self.assertEqual(list(load_targets(spy, TARGET).columns), KEYS + ["target"])
        spy.read.assert_called_once_with(columns=KEYS + [TARGET])

    def test_features_rejects_a_wrong_coverage_window_or_duplicate_keys(self):
        with self.assertRaisesRegex(ValueError, "holdout feature coverage"):
            load_features(self.dataset, FEATURES, dict(self.cohort, coverage_sha256="f" * 64))
        with self.assertRaisesRegex(ValueError, "outside the frozen holdout cohort"):
            load_features(self.dataset, FEATURES, dict(self.cohort, end="2027-02-01"))
        duplicate = pd.concat([self.data, self.data.iloc[:1]]).to_parquet(index=False)
        with self.assertRaisesRegex(ValueError, "duplicate key"):
            load_features(duplicate, FEATURES, self.cohort)

    def test_requires_frozen_features_and_unique_declared_schema_before_read(self):
        with self.assertRaisesRegex(ValueError, "unique feature columns"):
            load_features(self.dataset, FEATURES + [TARGET], self.cohort)
        names = list(self.data.columns)
        for columns in ([name for name in names if name != TARGET], names + [TARGET]):
            with self.subTest(columns=columns):
                parquet = Mock(schema_arrow=Mock(names=columns))
                with patch("evaluation.holdout_projection.ParquetFile", return_value=parquet):
                    with self.assertRaisesRegex(ValueError, "holdout Parquet schema"):
                        load_features(self.dataset, FEATURES, self.cohort)
                with self.assertRaisesRegex(ValueError, "holdout Parquet schema"):
                    load_targets(parquet, TARGET)
                parquet.read.assert_not_called()

    def test_predictions_require_exact_keys_and_finite_numeric_values(self):
        _, _, keys = load_features(self.dataset, FEATURES, self.cohort)
        forecasts = self.data[KEYS].assign(date=pd.to_datetime(self.data["date"], utc=True),
                                           candidate=[0.7, 0.2, 0.9], baseline=[0.3, 0.7, 0.6])
        self.assertIsNone(verify_predictions(forecasts.iloc[::-1], keys))
        wrong = forecasts.copy()
        wrong.loc[0, "numerai_ticker"] = "missing"
        with self.assertRaisesRegex(ValueError, "holdout prediction keys"):
            verify_predictions(wrong, keys)
        with self.assertRaisesRegex(ValueError, "holdout prediction columns"):
            verify_predictions(forecasts.assign(extra=0), keys)
        for invalid, message in ((forecasts.assign(candidate=True), "must be numeric"),
                                 (forecasts.assign(baseline=float("inf")), "must be finite")):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                verify_predictions(invalid, keys)
