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
                       "exposure_history_sha256": self.ledger.exposure_history_hash(), "max_queries": 1}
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
        self.assertEqual(self.ledger.get_protected_receipt(query)["metrics"], metrics)
        with self.assertRaisesRegex(ValueError, "different result"):
            self.ledger.finish(query, self.policy, dict(review, approved=False), metrics)
        modified = dict(self.components, model="b" * 64)
        with self.assertRaisesRegex(ValueError, "limit"):
            self.ledger.reserve("h1", self.ledger.register_candidate(modified))

    def test_receipt_integrity_is_checked(self):
        candidate = self.ledger.register_candidate(self.components)
        query = self.ledger.reserve("h1", candidate)
        self.ledger.claim(query, "job")
        review = {"candidate_id": candidate, "approved": True, "receipt_sha256": "f" * 64}
        metrics = {"key_sha256": self.cohort["coverage_sha256"], "spec_version": "v1", "numerai_tools_version": "0.4.3",
                   "daily": [{"date": "2020-04-01", "count": 3, "candidate": 0.2,
                              "baseline": 0.1, "difference": 0.1}],
                   "mean_difference": 0.1, "yearly_mean_difference": {"2020": 0.1}}
        self.ledger.finish(query, self.policy, review, metrics)
        self.registry.connection.execute("UPDATE holdout_receipts SET receipt_json = '{}' WHERE query_id = ?", (query,))
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            self.ledger.get_protected_receipt(query)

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

    def test_late_exposure_invalidates_cohort_and_blocks_completion(self):
        query = self.ledger.reserve("h1", self.ledger.register_candidate(self.components))
        self.ledger.claim(query, "job")
        exposure = {"start": "2020-06-01", "end": "2020-06-30", "label_start": "2020-06-01",
                    "label_end": "2020-09-01", "target": "target_jupiter_60", "source": "diagnostics",
                    "evidence_sha256": "f" * 64}
        self.ledger.record_exposure("leak", exposure)
        self.ledger.record_exposure("leak", exposure)
        self.assertEqual(self.ledger.get_query(query)["invalidating_exposure_id"], "leak")
        with self.assertRaisesRegex(ValueError, "invalidated"):
            self.ledger.reserve("h1", freeze_candidate(self.components))
        with self.assertRaisesRegex(ValueError, "invalidated"):
            self.ledger.finish(query, self.policy, {}, {})

    def test_exposure_history_hash_is_required_and_overlap_is_rejected(self):
        other = dict(self.cohort, start="2022-01-01", end="2022-06-01",
                     label_start="2022-01-01", label_end="2022-09-01")
        exposure = {"start": "2022-02-01", "end": "2022-02-28", "label_start": "2022-02-01",
                    "label_end": "2022-05-01", "target": "target_jupiter_60", "source": "research",
                    "evidence_sha256": "f" * 64}
        self.ledger.record_exposure("past", exposure)
        with self.assertRaisesRegex(ValueError, "snapshot"):
            self.ledger.register_cohort("h2", other)
        other["exposure_history_sha256"] = self.ledger.exposure_history_hash()
        with self.assertRaisesRegex(ValueError, "known exposure"):
            self.ledger.register_cohort("h2", other)

    def test_legacy_cohort_requires_explicit_audit_before_use(self):
        self.registry.connection.execute("DELETE FROM holdout_cohort_histories WHERE cohort_id = ?", ("h1",))
        candidate = self.ledger.register_candidate(self.components)
        with self.assertRaisesRegex(ValueError, "unverified"):
            self.ledger.reserve("h1", candidate)
        self.ledger.attest_legacy_cohort("h1", "f" * 64)
        self.ledger.attest_legacy_cohort("h1", "f" * 64)
        self.assertTrue(self.ledger.reserve("h1", candidate))
        with self.assertRaisesRegex(ValueError, "different audit"):
            self.ledger.attest_legacy_cohort("h1", "d" * 64)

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
