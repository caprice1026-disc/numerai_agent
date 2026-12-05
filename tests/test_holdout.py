from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest

import pandas as pd

from evaluation.holdout import COMPONENTS, HoldoutLedger, evaluate_gate, freeze_candidate, policy_hash
from evaluation.scorer import score
from registry.store import Registry, _json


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

    def _exposure(self, **changes):
        return {"start": "2022-02-01", "end": "2022-02-28", "label_start": "2022-02-01", "label_end": "2022-05-01",
                "target": self.cohort["target"], "source": "research", "evidence_sha256": "f" * 64, **changes}

    def _cohort_with_frozen_exposure(self):
        self.ledger.record_exposure("z-known", self._exposure())
        cohort = dict(self.cohort, start="2023-01-01", end="2023-12-31", label_start="2023-01-02",
                      label_end="2024-03-31", max_queries=2, exposure_history_sha256=self.ledger.exposure_history_hash())
        self.ledger.register_cohort("h2", cohort)
        return cohort

    def _passing_evidence(self, candidate, date):
        review = {"candidate_id": candidate, "approved": True, "receipt_sha256": "f" * 64}
        metrics = {"key_sha256": self.cohort["coverage_sha256"], "spec_version": self.policy["scorer_version"],
                   "numerai_tools_version": self.policy["numerai_tools_version"],
                   "daily": [{"date": date, "count": 3, "candidate": 0.2, "baseline": 0.1, "difference": 0.1}],
                   "mean_difference": 0.1, "yearly_mean_difference": {date[:4]: 0.1}}
        return review, metrics

    def test_label_intervals_may_overlap_own_feature_dates_but_not_precede_their_endpoints(self):
        cohort = dict(self.cohort, start="2022-01-01", end="2022-12-31", label_start="2022-01-01", label_end="2022-12-31")
        for invalid in (dict(cohort, label_start="2021-12-31"), dict(cohort, label_end="2022-12-30")):
            with self.subTest(cohort=invalid), self.assertRaisesRegex(ValueError, "label|interval|chronology"):
                self.ledger.register_cohort("h2", invalid)
        self.ledger.register_cohort("h2", cohort)
        self.assertTrue(self.ledger.reserve("h2", self.ledger.register_candidate(self.components)))

    def test_missing_or_rewritten_frozen_exposure_blocks_every_query_transition(self):
        cohort = self._cohort_with_frozen_exposure()
        candidate = self.ledger.register_candidate(self.components)
        running = self.ledger.reserve("h2", candidate)
        self.ledger.claim(running, "running-job")
        reserved = self.ledger.reserve("h2", self.ledger.register_candidate(dict(self.components, model="b" * 64)))
        review, metrics = self._passing_evidence(candidate, cohort["start"])
        connection = self.registry.connection
        original = connection.execute("SELECT * FROM holdout_exposures WHERE exposure_id='z-known'").fetchone()
        for replacement in (None, _json(self._exposure(source="rewritten"))):
            with self.subTest(replacement=replacement):
                try:
                    if replacement is None:
                        connection.execute("DELETE FROM holdout_exposures WHERE exposure_id='z-known'")
                    else:
                        connection.execute("UPDATE holdout_exposures SET definition=? WHERE exposure_id='z-known'",
                                           (replacement,))
                    with self.assertRaisesRegex(ValueError, "history|exposure|snapshot"):
                        self.ledger.reserve("h2", candidate)
                    with self.assertRaisesRegex(ValueError, "history|exposure|snapshot"):
                        self.ledger.claim(reserved, "new-job")
                    with self.assertRaisesRegex(ValueError, "history|exposure|snapshot"):
                        self.ledger.finish(running, self.policy, review, metrics)
                    self.assertEqual(self.ledger.get_query(reserved)["state"], "reserved")
                    self.assertEqual(self.ledger.get_query(running)["state"], "running")
                    self.assertIsNone(connection.execute("SELECT 1 FROM holdout_receipts").fetchone())
                finally:
                    connection.execute("INSERT OR REPLACE INTO holdout_exposures VALUES (?, ?, ?)", original)

    def test_later_non_overlapping_exposure_preserves_frozen_history(self):
        cohort = self._cohort_with_frozen_exposure()
        self.ledger.record_exposure("a-later", self._exposure(start="2025-02-01", end="2025-02-28",
                                                              label_start="2025-02-01", label_end="2025-05-01"))
        self.assertNotEqual(self.ledger.exposure_history_hash(), cohort["exposure_history_sha256"])
        candidate = self.ledger.register_candidate(self.components)
        query = self.ledger.reserve("h2", candidate)
        self.assertTrue(self.ledger.claim(query, "job"))
        self.assertEqual(self.ledger.finish(query, self.policy, *self._passing_evidence(candidate, cohort["start"])), "pass")

    def test_overlap_at_a_label_endpoint_blocks_use_without_the_invalidation_index(self):
        candidate = self.ledger.register_candidate(self.components)
        query = self.ledger.reserve("h1", candidate)
        self.ledger.claim(query, "job")
        self.ledger.record_exposure("late", self._exposure(start="2021-03-31", end="2021-04-15",
                                                          label_start="2021-03-31", label_end="2021-06-30"))
        self.assertEqual(self.ledger.get_query(query)["invalidating_exposure_id"], "late")
        self.registry.connection.execute("DELETE FROM holdout_invalidated WHERE cohort_id='h1'")
        with self.assertRaisesRegex(ValueError, "invalidated|overlap|exposure"):
            self.ledger.reserve("h1", candidate)
        with self.assertRaisesRegex(ValueError, "invalidated|overlap|exposure"):
            self.ledger.claim(query, "job")
        with self.assertRaisesRegex(ValueError, "invalidated|overlap|exposure"):
            self.ledger.finish(query, self.policy, *self._passing_evidence(candidate, self.cohort["start"]))
        self.assertEqual(self.ledger.get_query(query)["state"], "running")

    def test_valid_legacy_attestation_cannot_bypass_corrupt_registered_snapshot(self):
        connection = self.registry.connection
        normal_hash = self.cohort["exposure_history_sha256"]
        normal = connection.execute("SELECT * FROM holdout_cohort_histories WHERE cohort_id='h1'").fetchone()
        connection.execute("DELETE FROM holdout_cohort_histories WHERE cohort_id='h1'")
        self.ledger.record_exposure("later", self._exposure())
        self.ledger.attest_legacy_cohort("h1", "f" * 64)
        legacy_hash, legacy_snapshot = connection.execute(
            "SELECT s.sha256, s.snapshot FROM holdout_history_attestations a "
            "JOIN holdout_history_snapshots s ON s.sha256=a.history_sha256 WHERE a.cohort_id='h1'"
        ).fetchone()
        self.assertNotEqual(normal_hash, legacy_hash)
        connection.execute("INSERT INTO holdout_cohort_histories VALUES (?, ?)", normal)
        connection.execute("UPDATE holdout_history_snapshots SET snapshot=? WHERE sha256=?", (legacy_snapshot, normal_hash))
        with self.assertRaisesRegex(ValueError, "history|snapshot"):
            self.ledger.reserve("h1", self.ledger.register_candidate(self.components))

    def test_corrupt_legacy_snapshot_rejects_claim_and_cached_reservation(self):
        connection = self.registry.connection
        connection.execute("DELETE FROM holdout_cohort_histories WHERE cohort_id='h1'")
        self.ledger.record_exposure("later", self._exposure())
        self.ledger.attest_legacy_cohort("h1", "f" * 64)
        candidate = self.ledger.register_candidate(self.components)
        query = self.ledger.reserve("h1", candidate)
        connection.execute("UPDATE holdout_history_snapshots SET snapshot='[]' WHERE sha256=?",
                           (self.ledger.exposure_history_hash(),))
        with self.assertRaisesRegex(ValueError, "history|snapshot"):
            self.ledger.reserve("h1", candidate)
        with self.assertRaisesRegex(ValueError, "history|snapshot"):
            self.ledger.claim(query, "job")
        self.assertEqual(self.ledger.get_query(query)["state"], "reserved")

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
