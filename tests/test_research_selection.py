from contextlib import closing
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from orchestrator.research_selection import record_research_winner
from registry.model_selections import ModelSelections
from registry.store import Registry


class ResearchSelectionTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.database = self.root / "selections.sqlite"
        self.registry = Registry(self.database)
        self.addCleanup(self.registry.close)
        self.selections = ModelSelections(self.registry)
        self.image_id = "sha256:" + "a" * 64

    def _evidence(self, candidate, mean=None):
        baseline = 0.125
        difference = candidate - baseline
        qualification = "exposed retrospective comparison; not a holdout or point-in-time backtest"
        report = {"qualification": qualification, "metrics": {
            "spec_version": "real-exposed-corr-v1", "mean_difference": difference if mean is None else mean,
            "daily": [{"date": "2004-01-02", "count": 2, "candidate": candidate,
                       "baseline": baseline, "difference": difference}],
        }}
        report_bytes = json.dumps(report).encode()
        (self.root / "report.json").write_bytes(report_bytes)
        return {"provenance": {"qualification": qualification, "validation_rows": 2,
                               "baseline": {"trial_id": "leaves15", "model_sha256": "b" * 64,
                                            "report_sha256": "d" * 64},
                               "candidate": {"trial_id": "leaves7", "model_sha256": "c" * 64,
                                             "report_sha256": hashlib.sha256(report_bytes).hexdigest()}}}

    def _record(self, models, event_id="first", expected_previous=None):
        def verified(directory, image_id):
            self.assertFalse(self.registry.connection.in_transaction)
            self.assertEqual((directory, image_id), (self.root, self.image_id))
            return models

        with patch("orchestrator.research_selection.verified_models", side_effect=verified):
            return record_research_winner(self.selections, "campaign", self.root, self.image_id, event_id, expected_previous)

    def test_positive_difference_selects_candidate_and_stores_auditable_event(self):
        models = self._evidence(0.25)
        event = self._record(models)
        self.assertEqual((event["role"], event["scope"], event["event_id"]), ("research_winner", "campaign", "first"))
        self.assertIsNone(event["previous_event_id"])
        self.assertEqual(event["evidence"]["winner"], "candidate")
        self.assertEqual(event["evidence"]["trial_id"], "leaves7")
        self.assertEqual(event["evidence"]["model_sha256"], "c" * 64)
        self.assertEqual(event["evidence"]["mean_difference"], 0.125)
        self.assertEqual(event["evidence"]["comparison_report_sha256"], models["provenance"]["candidate"]["report_sha256"])
        self.assertEqual(self._record(models), event)
        with closing(Registry(self.database)) as registry:
            self.assertEqual(ModelSelections(registry).get_event("first"), event)

    def test_tie_and_negative_difference_keep_baseline(self):
        tied = self._record(self._evidence(0.125))
        lower = self._record(self._evidence(0.0), "second", "first")
        for event, mean in ((tied, 0.0), (lower, -0.125)):
            self.assertEqual(event["evidence"]["winner"], "baseline")
            self.assertEqual(event["evidence"]["trial_id"], "leaves15")
            self.assertEqual(event["evidence"]["model_sha256"], "b" * 64)
            self.assertEqual(event["evidence"]["mean_difference"], mean)
        self.assertEqual(lower["previous_event_id"], "first")

    def test_changed_report_refused_before_event(self):
        models = self._evidence(0.25)
        with (self.root / "report.json").open("ab") as stream:
            stream.write(b"\n")
        with self.assertRaisesRegex(ValueError, "differs from verified provenance"):
            self._record(models)
        self.assertIsNone(self.selections.get_event("first"))

    def test_hashed_report_with_inconsistent_mean_refused(self):
        models = self._evidence(0.25, mean=-0.125)
        with self.assertRaisesRegex(ValueError, "do not match the daily results"):
            self._record(models)
        self.assertIsNone(self.selections.get_event("first"))


if __name__ == "__main__":
    unittest.main()
