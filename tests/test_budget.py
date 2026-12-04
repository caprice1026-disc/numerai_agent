from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest

from orchestrator.budget import Budget
from registry.store import Registry


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "registry.sqlite"
        self.registry = Registry(self.path)
        self.addCleanup(self.registry.close)
        self.budget = Budget(self.registry)
        self.budget.configure("campaign", {"trials": 1, "tokens": 100})

    def test_unknown_usage_remains_reserved_then_is_settled(self):
        self.budget.reserve("campaign", "r1", {"trials": 1, "tokens": 80})
        self.budget.reserve("campaign", "r1", {"trials": 1, "tokens": 80})
        self.budget.settle("r1", {"trials": 1, "tokens": None})
        self.assertEqual(self.budget.remaining("campaign"), {"tokens": 20, "trials": 0})
        self.budget.settle("r1", {"trials": 1, "tokens": 50})
        self.assertEqual(self.budget.remaining("campaign")["tokens"], 50)
        with self.assertRaisesRegex(ValueError, "cannot be changed"):
            self.budget.settle("r1", {"trials": 1, "tokens": 49})

    def test_overrun_is_recorded_and_blocks_further_reservations(self):
        self.budget.reserve("campaign", "r1", {"tokens": 80})
        self.budget.settle("r1", {"tokens": 110})
        self.assertEqual(self.budget.remaining("campaign")["tokens"], -10)
        with self.assertRaisesRegex(ValueError, "exceeded"):
            self.budget.reserve("campaign", "r2", {"trials": 1})

    def test_observed_lower_bound_retains_reservation_and_records_overrun(self):
        self.budget.reserve("campaign", "r1", {"tokens": 80})
        evidence = {"source": "completed synthetic thread", "tokens": 30}
        first = self.budget.observe("r1", {"tokens": 30}, evidence)
        self.assertEqual(first, self.budget.observe("r1", {"tokens": 30}, evidence))
        self.assertEqual(self.budget.remaining("campaign")["tokens"], 20)
        self.budget.observe("r1", {"tokens": 110}, {"source": "more records", "tokens": 110})
        self.assertEqual(self.budget.remaining("campaign")["tokens"], -10)
        with self.assertRaisesRegex(ValueError, "decrease"):
            self.budget.observe("r1", {"tokens": 100}, evidence)
        with self.assertRaisesRegex(ValueError, "below"):
            self.budget.settle("r1", {"tokens": 100})
        self.budget.settle("r1", {"tokens": None})
        self.assertEqual(self.budget.remaining("campaign")["tokens"], -10)
        with self.assertRaisesRegex(ValueError, "exceeded"):
            self.budget.reserve("campaign", "r2", {"trials": 1})

    def test_concurrent_reservations_cannot_exceed_limit(self):
        def reserve(index):
            registry = Registry(self.path)
            try:
                budget = Budget(registry)
                try:
                    budget.reserve("campaign", f"r{index}", {"trials": 1})
                    return True
                except ValueError:
                    return False
            finally:
                registry.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(reserve, range(2)))
        self.assertEqual(sorted(outcomes), [False, True])
        self.assertEqual(self.budget.remaining("campaign")["trials"], 0)


if __name__ == "__main__":
    unittest.main()
