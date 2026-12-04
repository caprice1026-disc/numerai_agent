from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest

import pandas as pd

from evaluation.holdout import COMPONENTS, HoldoutLedger, evaluate_gate, freeze_candidate, policy_hash
from evaluation.scorer import score
from registry.store import Registry


class HoldoutTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "registry.sqlite"
        self.registry = Registry(self.path)
        self.addCleanup(self.registry.close)
        self.ledger = HoldoutLedger(self.registry)
        self.components = dict.fromkeys(COMPONENTS, "a" * 64)
        self.policy = {"min_dates": 1, "min_mean_difference": 0.01,
                       "min_yearly_difference": -0.1, "scorer_version": "v1", "numerai_tools_version": "0.4.3"}
        self.cohort = {"start": "2020-01-01", "end": "2020-12-31",
                       "label_start": "2020-01-02", "label_end": "2021-03-31",
                       "target": "target_jupiter_60", "dataset_sha256": "b" * 64,
                       "coverage_sha256": "c" * 64, "policy_sha256": policy_hash(self.policy),
                       "exposure_history_sha256": "e" * 64, "max_queries": 1}
        self.ledger.register_cohort("h1", self.cohort)

    def test_candidate_is_derived_from_all_components(self):
        original = freeze_candidate(self.components)
        for name in COMPONENTS:
            modified = dict(self.components)
            modified[name] = "b" * 64
            self.assertNotEqual(original, freeze_candidate(modified))

    def test_same_candidate_is_cached_and_results_are_immutable(self):
        candidate = self.ledger.register_candidate(self.components)
        query = self.ledger.reserve("h1", candidate)
        self.assertEqual(query, self.ledger.reserve("h1", candidate))
        self.assertTrue(self.ledger.claim(query, "job-1"))
        self.assertFalse(self.ledger.claim(query, "job-1"))
        with self.assertRaisesRegex(ValueError, "different job"):
            self.ledger.claim(query, "job-2")
        review = {"candidate_id": candidate, "approved": True, "receipt_sha256": "f" * 64}
        metrics = {"key_sha256": self.cohort["coverage_sha256"], "spec_version": "v1", "numerai_tools_version": "0.4.3",
                   "daily": [{"date": "2020-04-01", "count": 3, "candidate": 0.2,
                              "baseline": 0.1, "difference": 0.1}],
                   "mean_difference": 0.1, "yearly_mean_difference": {"2020": 0.1}}
        self.ledger.finish(query, self.policy, review, metrics)
        self.ledger.finish(query, self.policy, review, metrics)
        self.assertEqual(self.ledger.get_query(query)["decision"], "pass")
        with self.assertRaisesRegex(ValueError, "different result"):
            self.ledger.finish(query, self.policy, dict(review, approved=False), metrics)
        modified = dict(self.components, model="b" * 64)
        with self.assertRaisesRegex(ValueError, "limit"):
            self.ledger.reserve("h1", self.ledger.register_candidate(modified))

    def test_overlapping_period_or_label_interval_cannot_be_renamed(self):
        overlapping = dict(self.cohort, start="2021-01-01", end="2021-12-31", label_start="2021-03-01", label_end="2022-01-01")
        with self.assertRaisesRegex(ValueError, "overlaps"):
            self.ledger.register_cohort("renamed", overlapping)
        overlapping = dict(self.cohort, label_start="2022-01-01", label_end="2023-01-01")
        with self.assertRaisesRegex(ValueError, "overlaps"):
            self.ledger.register_cohort("renamed", overlapping)

    def test_concurrent_candidates_respect_limit(self):
        candidates = [self.ledger.register_candidate(dict(self.components, model=value * 64)) for value in ("b", "c")]

        def reserve(candidate):
            registry = Registry(self.path)
            try:
                try:
                    return HoldoutLedger(registry).reserve("h1", candidate)
                except ValueError:
                    return None
            finally:
                registry.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(reserve, candidates))
        self.assertEqual(sum(result is not None for result in results), 1)

    def test_concurrent_claims_allow_one_scorer_launch(self):
        query = self.ledger.reserve("h1", self.ledger.register_candidate(self.components))

        def claim(_):
            registry = Registry(self.path)
            try:
                return HoldoutLedger(registry).claim(query, "job-1")
            finally:
                registry.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(claim, range(2)))
        self.assertEqual(sorted(outcomes), [False, True])
        self.assertEqual(self.ledger.get_query(query)["state"], "running")

    def test_gate_checks_frozen_policy_review_coverage_and_metrics(self):
        candidate = freeze_candidate(self.components)
        policy = {"min_dates": 1, "min_mean_difference": 0.01,
                  "min_yearly_difference": -0.1, "scorer_version": "v1", "numerai_tools_version": "0.4.3"}
        cohort = dict(self.cohort, policy_sha256=policy_hash(policy))
        review = {"candidate_id": candidate, "approved": True, "receipt_sha256": "f" * 64}
        metrics = {"key_sha256": cohort["coverage_sha256"], "spec_version": "v1", "numerai_tools_version": "0.4.3",
                   "daily": [{"date": "2020-04-01", "count": 3, "candidate": 0.2,
                              "baseline": 0.1, "difference": 0.1}],
                   "mean_difference": 0.1, "yearly_mean_difference": {"2020": 0.1}}
        self.assertEqual(evaluate_gate(cohort, candidate, policy, review, metrics)["decision"], "pass")
        self.assertEqual(evaluate_gate(cohort, candidate, policy, dict(review, approved=False), metrics)["decision"], "fail")
        with self.assertRaisesRegex(ValueError, "coverage"):
            evaluate_gate(cohort, candidate, policy, review, dict(metrics, key_sha256="0" * 64))
        with self.assertRaisesRegex(ValueError, "policy"):
            evaluate_gate(cohort, candidate, dict(policy, min_dates=2), review, metrics)
        with self.assertRaisesRegex(ValueError, "aggregate"):
            evaluate_gate(cohort, candidate, policy, review, dict(metrics, mean_difference=0.2))

    def test_gate_accepts_fixed_scorer_output(self):
        keys = {"date": ["2020-04-01"] * 4, "numerai_ticker": list("ABCD")}
        targets = pd.DataFrame({**keys, "target": [0.0, 0.25, 0.75, 1.0]})
        candidate = pd.DataFrame({**keys, "prediction": [0.1, 0.3, 0.8, 0.9]})
        baseline = pd.DataFrame({**keys, "prediction": [0.3, 0.1, 0.9, 0.8]})
        metrics = score(targets, candidate, baseline, "v1")
        cohort = dict(self.cohort, coverage_sha256=metrics["key_sha256"])
        candidate_id = freeze_candidate(self.components)
        review = {"candidate_id": candidate_id, "approved": True, "receipt_sha256": "f" * 64}
        result = evaluate_gate(cohort, candidate_id, self.policy, review, metrics)
        self.assertIn(result["decision"], ("pass", "fail"))


if __name__ == "__main__":
    unittest.main()
