from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest

from evaluation.holdout import COMPONENTS, HoldoutLedger, freeze_candidate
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
        self.cohort = {"start": "2020-01-01", "end": "2020-12-31",
                       "label_start": "2020-01-02", "label_end": "2021-03-31",
                       "target": "target_jupiter_60", "dataset_sha256": "b" * 64,
                       "coverage_sha256": "c" * 64, "policy_sha256": "d" * 64,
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
        self.ledger.finish(query, "pass", "f" * 64)
        self.ledger.finish(query, "pass", "f" * 64)
        self.assertEqual(self.ledger.get_query(query)["decision"], "pass")
        with self.assertRaisesRegex(ValueError, "different result"):
            self.ledger.finish(query, "fail", "f" * 64)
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


if __name__ == "__main__":
    unittest.main()
