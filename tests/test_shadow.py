import copy
import unittest

from meta_research.shadow import CONDITION_KEYS, compare, suite_hash


class ShadowTests(unittest.TestCase):
    def setUp(self):
        self.suite = {"task_ids": ["reproduce", "recover"], "seeds": [1, 2],
                      "data_sha256": "a" * 64, "model_holdout_sha256": "b" * 64,
                      "exposure_history_sha256": "c" * 64}
        conditions = dict.fromkeys(CONDITION_KEYS, "d" * 64)
        conditions["data"] = self.suite["data_sha256"]
        conditions["suite"] = suite_hash(self.suite)
        observations = [{"task_id": task, "seed": seed, "success": True, "constraint_violation": False,
                         "usage_complete": True, "llm_tokens": 10, "wall_seconds": 2, "trials": 1}
                        for task in self.suite["task_ids"] for seed in self.suite["seeds"]]
        self.control = {"method_sha256": "e" * 64, "conditions": conditions,
                        "budget": {"llm_tokens": 50, "wall_seconds": 20, "max_trials": 4},
                        "observations": observations}
        self.candidate = copy.deepcopy(self.control)
        self.candidate["method_sha256"] = "f" * 64
        self.candidate["observations"][0]["success"] = False

    def test_paired_results_include_failures_and_costs(self):
        result = compare(self.suite, self.control, self.candidate)
        self.assertEqual(result["control"]["success_count"], 4)
        self.assertEqual(result["candidate"]["success_count"], 3)
        self.assertEqual(result["candidate"]["usage"]["llm_tokens"], 40)
        self.assertEqual(len(result["paired"]), 4)
        self.assertTrue(result["control"]["constraint_clean"])
        self.assertFalse(result["control"]["eligible"])
        self.assertIn("not independently verified", result["eligibility_reason"])

    def test_rejects_different_conditions_missing_usage_and_extra_cost(self):
        modified = copy.deepcopy(self.candidate)
        modified["conditions"]["llm"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "conditions"):
            compare(self.suite, self.control, modified)
        modified = copy.deepcopy(self.candidate)
        modified["observations"].pop()
        with self.assertRaisesRegex(ValueError, "missing"):
            compare(self.suite, self.control, modified)
        modified = copy.deepcopy(self.candidate)
        modified["observations"][0]["usage_complete"] = False
        with self.assertRaisesRegex(ValueError, "usage"):
            compare(self.suite, self.control, modified)
        modified = copy.deepcopy(self.candidate)
        modified["observations"][0]["llm_tokens"] = 100
        with self.assertRaisesRegex(ValueError, "budget"):
            compare(self.suite, self.control, modified)

    def test_constraint_violation_is_not_hidden_by_success_rate(self):
        self.candidate["observations"][0]["constraint_violation"] = True
        result = compare(self.suite, self.control, self.candidate)
        self.assertFalse(result["candidate"]["eligible"])
        self.assertFalse(result["candidate"]["constraint_clean"])
        self.assertEqual(result["candidate"]["constraint_violations"], 1)

    def test_same_holdout_data_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "holdout"):
            suite_hash(dict(self.suite, data_sha256=self.suite["model_holdout_sha256"]))


if __name__ == "__main__":
    unittest.main()
