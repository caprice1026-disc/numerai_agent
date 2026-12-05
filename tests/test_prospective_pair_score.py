from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import pandas as pd

from orchestrator import prospective_pair_score


class ProspectivePairScoreTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve(strict=True)
        self.output = self.root / prospective_pair_score.RESULT_NAME
        self.label_path = self.root / "labels.parquet"
        self.labels = pd.DataFrame({"date": ["2000-01-01"] * 3, "numerai_ticker": ["NA", "B", "C"],
                                    "data_type": ["validation"] * 3, "target_test": [0.0, 0.5, 1.0]})
        predictions = self.labels[["date", "numerai_ticker"]].assign(candidate=[0.2, 0.4, 0.6], baseline=[0.6, 0.4, 0.2])
        prediction_path = self.root / prospective_pair_score.PREDICTIONS
        prediction_path.parent.mkdir(parents=True)
        prediction_bytes = predictions.to_parquet(index=False)
        prediction_path.write_bytes(prediction_bytes)
        keys = [["2000-01-01", ticker] for ticker in sorted(self.labels["numerai_ticker"])]
        coverage_sha256 = hashlib.sha256(json.dumps(keys, separators=(",", ":")).encode("utf-8")).hexdigest()
        self.receipt_sha256 = "1" * 64
        self.capture = {"round": {"number": 2, "id": "test-round", "date": "2000-01-01", "target": "target_test",
                                  "resolveTime": "2000-04-01T00:00:00Z"},
                        "rows": 3, "predictions_sha256": hashlib.sha256(prediction_bytes).hexdigest(), "coverage_sha256": coverage_sha256,
                        "receipt_sha256": self.receipt_sha256, "scoring": prospective_pair_score.scoring_spec()}
        self.round = {"number": 2, "id": "test-round", "target": "target_test", "dataDatestamp": 20000101,
                      "resolvedGeneral": True, "resolveTime": datetime(2000, 4, 2, tzinfo=timezone.utc)}
        self.api = Mock()
        self.api.list_rounds.return_value = [self.round]
        verification = patch("orchestrator.prospective_pair.verify", return_value=self.capture)
        self.verify = verification.start()
        self.addCleanup(verification.stop)

    def _write_labels(self, labels):
        payload = labels.to_parquet(index=False)
        self.label_path.write_bytes(payload)
        return hashlib.sha256(payload).hexdigest()

    def _run(self, label_sha256):
        return prospective_pair_score.run(self.api, self.root, self.receipt_sha256, self.label_path, label_sha256)

    def test_scores_the_same_keys_and_does_not_overwrite_the_result(self):
        label_sha256 = self._write_labels(self.labels.iloc[::-1])
        result = self._run(label_sha256)
        self.verify.assert_called_once_with(self.root, expected_receipt_sha256=self.receipt_sha256)
        self.assertEqual(result["scoring"], self.capture["scoring"])
        self.assertEqual(result["labels_projection_sha256"], label_sha256)
        self.assertEqual(result["receipt_sha256"], self.receipt_sha256)
        self.assertEqual(result["coverage_sha256"], self.capture["coverage_sha256"])
        daily, = result["metrics"]["daily"]
        self.assertEqual((daily["date"], daily["count"]), ("2000-01-01", 3))
        self.assertAlmostEqual(daily["candidate"], 1.0)
        self.assertAlmostEqual(daily["baseline"], -1.0)
        self.assertAlmostEqual(daily["difference"], 2.0)
        self.assertEqual(json.loads(self.output.read_bytes()), result)
        with self.assertRaises(FileExistsError):
            self._run(label_sha256)

    def test_requires_resolution_and_frozen_scorer_before_opening_labels(self):
        with patch.object(prospective_pair_score, "_checked_bytes", side_effect=AssertionError("unexpected file read")) as read:
            self.round["resolvedGeneral"] = False
            with self.assertRaisesRegex(ValueError, "not resolved"):
                self._run("2" * 64)
            self.round["resolvedGeneral"] = True
            self.capture["scoring"] = dict(self.capture["scoring"], version="different-version")
            with self.assertRaisesRegex(ValueError, "scoring specification"):
                self._run("2" * 64)
            read.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_rejects_mismatched_invalid_or_unverified_labels(self):
        replaced_ticker = self.labels.assign(numerai_ticker=["D", "B", "C"])
        for labels, error in ((self.labels.assign(extra=0), "exact date"),
                              (self.labels.assign(data_type="train"), "validation rows"),
                              (replaced_ticker, "key sets must match"),
                              (self.labels.assign(target_test=[0.0, None, 1.0]), "finite"),
                              (self.labels.assign(target_test=0.0), "constant")):
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                self._run(self._write_labels(labels))
            self.assertFalse(self.output.exists())
        label_sha256 = self._write_labels(self.labels)
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self._run("0" * 64)
        self.capture["coverage_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "coverage differs"):
            self._run(label_sha256)
        self.assertFalse(self.output.exists())
