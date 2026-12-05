from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import pandas as pd

from orchestrator import prospective_pair


class ProspectivePairCoverageTests(unittest.TestCase):
    def setUp(self):
        self.round = {"date": "2026-12-03"}
        self.live = pd.DataFrame({"date": [self.round["date"]] * 3, "numerai_ticker": ["NA", "B", "C"],
                                  "feature_1": [12, 18, 24]})
        self.predictions = self.live[["date", "numerai_ticker"]].assign(candidate=[0.3, 0.8, 1.0],
                                                                       baseline=[0.7, 0.6, 1.0])

    def test_accepts_identical_date_and_keys_in_any_order(self):
        keys = [[self.round["date"], ticker] for ticker in ("B", "C", "NA")]
        expected = hashlib.sha256(json.dumps(keys, separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(prospective_pair._check_predictions(self.predictions.iloc[::-1], self.live, self.round),
                         expected)

    def test_rejects_missing_replaced_or_duplicate_stocks_and_wrong_dates(self):
        predictions = self.predictions
        replacements = {
            "missing": predictions.iloc[:-1],
            "foreign ticker": predictions.assign(numerai_ticker=["NA", "B", "foreign"]),
            "duplicate ticker": predictions.assign(numerai_ticker=["NA", "B", "B"]),
            "wrong date": predictions.assign(date=[self.round["date"], self.round["date"], "2026-12-04"]),
        }
        for name, bad in replacements.items():
            with self.subTest(coverage=name), self.assertRaises(ValueError):
                prospective_pair._check_predictions(bad, self.live, self.round)

    def test_rejects_missing_prediction_column_and_non_finite_values(self):
        for bad in (self.predictions.drop(columns="baseline"), self.predictions.assign(candidate=[0.5, float("inf"), 0.8])):
            with self.subTest(columns=bad.columns.tolist()), self.assertRaises(ValueError):
                prospective_pair._check_predictions(bad, self.live, self.round)


class ProspectivePairCaptureTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve(strict=True)
        self.source = self.root / "capture"
        self.source.mkdir()
        self.output = self.root / "pair"
        self.comparison = self.root / "comparison"
        self.comparison.mkdir()
        now = datetime.now(timezone.utc)
        times = {"openTime": now - timedelta(hours=1), "closeTime": now + timedelta(hours=1),
                 "scoreTime": now + timedelta(days=5), "resolveTime": now + timedelta(days=60)}
        self.round = {"number": 1413, "id": "fixture-round", "target": "target_jupiter_60", "resolvedGeneral": False,
                      "date": "2026-12-03", **{name: date.isoformat() for name, date in times.items()}}
        self.remote = {name: value for name, value in self.round.items() if name != "date"}
        self.remote.update(times, dataDatestamp=20261203)
        self.api = Mock()
        self.api.list_rounds.return_value = [self.remote]
        self.features = ["feature_1"]
        self.baseline = b"fixture baseline model"
        self.candidate = b"fixture comparison model"
        live = pd.DataFrame({"date": [self.round["date"]] * 3, "numerai_ticker": ["NA", "B", "C"],
                             "feature_1": [12, 18, 24], "data_type": ["live"] * 3, self.round["target"]: [None] * 3})
        snapshot = live.to_parquet(index=False)
        feature_bytes = live[["numerai_ticker", "date", *self.features]].to_parquet(index=False)
        source_receipt = json.dumps({"definition": {"round": self.round, "features": self.features},
                                     "sha256": {"features": hashlib.sha256(feature_bytes).hexdigest()}}).encode()
        (self.source / "receipt.json").write_bytes(source_receipt)
        (self.source / "live.parquet").write_bytes(snapshot)
        (self.source / "input").mkdir()
        (self.source / "input" / "live.parquet").write_bytes(feature_bytes)
        self.source_receipt_sha256 = hashlib.sha256(source_receipt).hexdigest()
        self.verified_source = {"round": 1413, "rows": len(live), "receipt_sha256": self.source_receipt_sha256,
                                "snapshot_sha256": hashlib.sha256(snapshot).hexdigest(), "predictions_sha256": "c" * 64}

    def fake_execute(self, registry, attempt_id, image_id, inputs, outputs, *_args, **_kwargs):
        self.assertEqual(image_id, prospective_pair.TRAINING_IMAGE)
        self.assertEqual((inputs / "candidate.txt").read_bytes(), self.candidate)
        self.assertEqual((inputs / "baseline.txt").read_bytes(), self.baseline)
        features = pd.read_parquet(inputs / "features.parquet")
        self.assertEqual(features.columns.tolist(), ["date", "numerai_ticker", *self.features])
        attempt = registry.get_attempt(attempt_id)
        self.assertTrue(registry.start_attempt(attempt_id, attempt["external_job_id"]))
        forecast = features[["date", "numerai_ticker"]].assign(candidate=[0.3, 0.8, 1.0], baseline=[0.7, 0.6, 1.0])
        forecast.to_parquet(outputs / "predictions.parquet", index=False)
        result = {"spec_sha256": "d" * 64, "exit_code": 0, "timed_out": False}
        registry.finish_attempt(attempt_id, "succeeded", result)
        return result

    def capture(self):
        models = {"features": self.features, "baseline": self.baseline, "candidate": self.candidate,
                  "provenance": {"target": self.round["target"]}}
        with (patch.object(prospective_pair.prospective_live, "verify", return_value=self.verified_source),
              patch.object(prospective_pair, "verified_models", return_value=models),
              patch("orchestrator.holdout_inference.execute", side_effect=self.fake_execute) as inference):
            result = prospective_pair.capture(self.api, self.source, self.source_receipt_sha256, self.comparison, self.output)
        inference.assert_called_once()
        return result

    def test_capture_and_read_only_verification_bind_predictions(self):
        result = self.capture()
        self.assertEqual(result["round"], self.round)
        self.assertEqual(result["rows"], 3)
        self.assertEqual(result["scoring"], prospective_pair.scoring_spec())
        self.assertEqual(self.api.list_rounds.call_count, 2)
        forecast = self.output / "inference" / "output" / "predictions.parquet"
        self.assertEqual(result["predictions_sha256"], hashlib.sha256(forecast.read_bytes()).hexdigest())
        before = {path: path.read_bytes() for path in self.output.rglob("*") if path.is_file()}
        self.assertEqual(prospective_pair.verify(self.output, result["receipt_sha256"]), result)
        self.assertEqual({path: path.read_bytes() for path in self.output.rglob("*") if path.is_file()}, before)
        with self.assertRaisesRegex(ValueError, "receipt|SHA-256"):
            prospective_pair.verify(self.output, "0" * 64)

        forecast.write_bytes(b"changed synthetic forecast")
        changed = {**before, forecast: forecast.read_bytes()}
        with self.assertRaisesRegex(ValueError, "prediction|SHA-256|artifact"):
            prospective_pair.verify(self.output, result["receipt_sha256"])
        self.assertEqual({path: path.read_bytes() for path in self.output.rglob("*") if path.is_file()}, changed)

    def test_round_closes_during_capture_without_a_receipt(self):
        close = datetime.now(timezone.utc) - timedelta(minutes=1)
        self.api.list_rounds.side_effect = [[self.remote], [dict(self.remote, closeTime=close)]]
        with self.assertRaisesRegex(ValueError, "capture window"):
            self.capture()
        self.assertEqual(self.api.list_rounds.call_count, 2)
        self.assertFalse((self.output / "receipt.json").exists())
        database = self.output / "registry.sqlite"
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as connection:
            state = connection.execute("SELECT state FROM trials WHERE trial_id=?", (prospective_pair.TRIAL,)).fetchone()
        self.assertEqual(state, ("interrupted",))
