from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import unittest

from meta_research.shadow import CONDITION_KEYS
from meta_research.suite_ledger import SuiteLedger


class SuiteLedgerTests(unittest.TestCase):
    def setUp(self):
        base = Path(tempfile.gettempdir()).resolve(strict=True)
        temporary = tempfile.TemporaryDirectory(dir=base)
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve(strict=True)
        self.assertEqual(root.parent, base)
        self.path = root / "suite.sqlite"
        self.ledger = SuiteLedger(self.path)
        self.addCleanup(self.ledger.close)
        self.plan = {
            "selection": [{"id": "selection-a", "input": {"count": 4, "limit": 3},
                           "source_sha256": "1" * 64, "rubric_sha256": "2" * 64}],
            "confirmation": [{"id": "confirmation-b", "input": {"job": "unknown"},
                              "source_sha256": "3" * 64, "rubric_sha256": "4" * 64}],
            "seeds": [1, 2], "model_holdout_sha256": "5" * 64,
            "methods": {"control": "6" * 64, "candidate": "7" * 64},
            "conditions": {key: "8" * 64 for key in CONDITION_KEYS - {"data", "suite"}},
            "budget": {"llm_tokens": 20, "wall_seconds": 10, "max_trials": 2},
        }

    def _arms(self, stage):
        return [
            {"method_sha256": digest, "conditions": stage["conditions"], "budget": stage["budget"],
             "observations": [{"task_id": task, "seed": seed, "success": True, "constraint_violation": False,
                               "usage_complete": True, "llm_tokens": 5, "wall_seconds": 1, "trials": 1}
                              for task in stage["suite"]["task_ids"] for seed in stage["suite"]["seeds"]]}
            for digest in (stage["methods"]["control"], stage["methods"]["candidate"])
        ]

    def test_confirmation_requires_completed_selection_and_fixed_methods(self):
        study = self.ledger.register(**self.plan)
        with self.assertRaisesRegex(ValueError, "completed selection"):
            self.ledger.reserve(study, "confirmation", self.plan["confirmation"])
        selection = self.ledger.reserve(study, "selection", self.plan["selection"])
        control, candidate = self._arms(selection)
        with self.assertRaisesRegex(ValueError, "registered study"):
            self.ledger.finish(study, "selection", control, dict(candidate, method_sha256="a" * 64))
        result = self.ledger.finish(study, "selection", control, candidate)
        self.assertFalse(result["candidate"]["eligible"])
        self.assertEqual(result, self.ledger.finish(study, "selection", control, candidate))
        candidate["observations"][0]["success"] = False
        with self.assertRaisesRegex(ValueError, "cannot be replaced"):
            self.ledger.finish(study, "selection", control, candidate)
        confirmation = self.ledger.reserve(study, "confirmation", self.plan["confirmation"])
        self.assertEqual(confirmation["methods"], self.plan["methods"])
        self.assertNotEqual(selection["conditions"]["suite"], confirmation["conditions"]["suite"])
        result = self.ledger.finish(study, "confirmation", *self._arms(confirmation))
        self.assertEqual(result["control"]["success_count"], 2)
        with self.assertRaisesRegex(ValueError, "cannot be released again"):
            self.ledger.reserve(study, "confirmation", self.plan["confirmation"])

    def test_overlap_checks_content_despite_renaming_and_detects_shared_source(self):
        case = self.plan["selection"][0]
        with self.assertRaisesRegex(ValueError, "overlap"):
            renamed = dict(case, id="another", input={"limit": 3, "count": 4}, source_sha256="a" * 64)
            self.ledger.register(**dict(self.plan, confirmation=[renamed]))
        shared_source = dict(self.plan["confirmation"][0], source_sha256=case["source_sha256"])
        with self.assertRaisesRegex(ValueError, "overlap"):
            self.ledger.register(**dict(self.plan, confirmation=[shared_source]))
        study = self.ledger.register(**self.plan)
        selection = self.ledger.reserve(study, "selection", self.plan["selection"])
        self.ledger.finish(study, "selection", *self._arms(selection))
        self.ledger.mark_exposed([dict(self.plan["confirmation"][0], id="renamed")])
        with self.assertRaisesRegex(ValueError, "became exposed"):
            self.ledger.reserve(study, "confirmation", self.plan["confirmation"])

    def test_two_connections_cannot_consume_the_same_reservation(self):
        study = self.ledger.register(**self.plan)
        barrier = threading.Barrier(2, timeout=10)

        def start():
            ledger = SuiteLedger(self.path)
            try:
                barrier.wait()
                try:
                    ledger.reserve(study, "selection", self.plan["selection"])
                except ValueError as exc:
                    return str(exc)
                return "reserved"
            finally:
                ledger.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.submit(start), pool.submit(start)
            self.assertCountEqual((first.result(timeout=15), second.result(timeout=15)),
                                  ("reserved", "stage already reserved; it cannot be released again"))
        with self.assertRaisesRegex(ValueError, "cannot be released again"):
            self.ledger.reserve(study, "selection", self.plan["selection"])
