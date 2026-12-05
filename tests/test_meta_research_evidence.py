import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from meta_research import research_evidence


@unittest.skipUnless(os.environ.get("NUMERAI_TEST_REAL") == "1", "real snapshot and Docker image are opt-in")
class ResearchEvidenceTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parent.parent
        self.baseline = root / "runs/real-research-baseline-20261205"
        self.comparison = root / "runs/real-research-comparison-20261205"

    def test_real_evidence_is_recomputed_and_does_not_claim_independence(self):
        evidence = research_evidence.build(self.baseline, self.comparison)
        self.assertEqual(evidence["validation_days"], 12)
        self.assertEqual(evidence["controller_code"], "not recorded at trial start")
        self.assertIsNone(evidence["candidate_job_budget"]["actual"]["wall_seconds"])
        self.assertIn("not an independent meta suite or model holdout", evidence["limitations"])
        serialized = json.dumps(evidence)
        self.assertNotIn(str(self.baseline), serialized)
        self.assertNotIn("numerai_ticker", serialized)

    def test_different_recomputed_metrics_are_rejected(self):
        actual_score = research_evidence.score

        def altered(*args, **kwargs):
            metrics = actual_score(*args, **kwargs)
            metrics["mean_difference"] += 1
            return metrics

        with patch.object(research_evidence, "score", side_effect=altered):
            with self.assertRaisesRegex(ValueError, "recomputed metrics differ"):
                research_evidence.build(self.baseline, self.comparison)


if __name__ == "__main__":
    unittest.main()
