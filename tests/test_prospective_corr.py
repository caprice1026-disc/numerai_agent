from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir
import unittest
from unittest.mock import Mock, patch

import pandas as pd

from orchestrator import prospective_corr


class ProspectiveCorrTests(unittest.TestCase):
    def setUp(self):
        self.captured = {"number": 2, "id": "test-round", "target": "target_test",
                         "date": "2000-01-01", "resolveTime": "2000-04-01T00:00:00Z"}
        self.row = {"number": 2, "id": "test-round", "target": "target_test", "dataDatestamp": 20000101,
                    "resolvedGeneral": True, "resolveTime": datetime(2000, 4, 2, tzinfo=timezone.utc)}
        self.api = Mock()
        self.api.list_rounds.return_value = [self.row]
        self.labels = pd.DataFrame({"date": ["2000-01-01"] * 3, "numerai_ticker": ["NA", "B", "C"],
                                    "data_type": ["validation"] * 3, "target_test": [0.0, 0.5, 1.0]})
        self.predictions = self.labels[["date", "numerai_ticker"]].assign(prediction=[0.2, 0.4, 0.6])

    def test_resolved_gate_checks_round_and_latest_resolution(self):
        self.assertTrue(prospective_corr._require_resolved(self.api, self.captured)["resolvedGeneral"])
        self.row["dataDatestamp"] = 20000102
        with self.assertRaisesRegex(ValueError, "identity"):
            prospective_corr._require_resolved(self.api, self.captured)
        self.row["dataDatestamp"] = 20000101
        self.row["resolveTime"] = datetime(2999, 1, 1, tzinfo=timezone.utc)
        with self.assertRaisesRegex(ValueError, "resolution time"):
            prospective_corr._require_resolved(self.api, self.captured)

    def test_local_corr_rejects_incomplete_targets_and_ticker_replacement(self):
        predictions = self.predictions.to_csv(index=False).encode()
        shuffled = self.labels.iloc[::-1].to_parquet(index=False)
        self.assertAlmostEqual(prospective_corr._local_corr(shuffled, predictions, self.captured, 3), 1.0)
        wrong = self.labels.copy()
        wrong.loc[0, "numerai_ticker"] = "D"
        with self.assertRaisesRegex(ValueError, "keys must match"):
            prospective_corr._local_corr(wrong.to_parquet(index=False), predictions, self.captured, 3)
        wrong = self.labels.copy()
        wrong.loc[0, "target_test"] = None
        with self.assertRaisesRegex(ValueError, "finite"):
            prospective_corr._local_corr(wrong.to_parquet(index=False), predictions, self.captured, 3)

    def test_run_reads_labels_only_when_resolved_and_never_overwrites_score(self):
        base = Path(gettempdir()).resolve(strict=True)
        with TemporaryDirectory(dir=base) as directory:
            root = Path(directory).resolve(strict=True)
            self.assertEqual(root.parent, base)
            receipt = json.dumps({"definition": {"round": self.captured, "candidate_id": "test-candidate"}}).encode()
            (root / "receipt.json").write_bytes(receipt)
            receipt_sha = hashlib.sha256(receipt).hexdigest()
            predictions = self.predictions.to_csv(index=False).encode()
            (root / "predictions.csv").write_bytes(predictions)
            capture = {"predictions_sha256": hashlib.sha256(predictions).hexdigest(), "rows": 3}
            label_path = root / "labels.parquet"
            labels = self.labels.to_parquet(index=False)
            labels_sha = hashlib.sha256(labels).hexdigest()
            with patch.object(prospective_corr.prospective_live, "verify", return_value=capture):
                self.row["resolvedGeneral"] = False
                with self.assertRaisesRegex(ValueError, "not resolved"):
                    prospective_corr.run(self.api, root, receipt_sha, label_path, labels_sha)
                self.assertFalse((root / "observed-corr.json").exists())
                self.row["resolvedGeneral"] = True
                label_path.write_bytes(labels)
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    prospective_corr.run(self.api, root, receipt_sha, label_path, "0" * 64)
                result = prospective_corr.run(self.api, root, receipt_sha, label_path, labels_sha)
                self.assertAlmostEqual(result["local_corr"], 1.0)
                self.assertEqual(result["labels_projection_sha256"], labels_sha)
                self.assertEqual(json.loads((root / "observed-corr.json").read_bytes()), result)
                with self.assertRaises(FileExistsError):
                    prospective_corr.run(self.api, root, receipt_sha, label_path, labels_sha)
