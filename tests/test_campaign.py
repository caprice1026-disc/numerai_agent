import copy
import json
from pathlib import Path
import tempfile
import unittest

from orchestrator.campaign import load_campaign, validate_campaign


class CampaignTests(unittest.TestCase):
    def setUp(self):
        self.config = {
            "dataset_snapshot": "snapshot-sha256", "target": "target_jupiter_60",
            "feature_set": "small", "split_version": "v1", "scorer_version": "v1",
            "baseline_version": "v1", "runtime_version": "v1", "model_change_scope": "trees",
            "start_date": "2020-01-01", "end_date": "2024-01-01", "seed": 42,
            "budget": dict.fromkeys(("cpu_cores", "ram_mb", "max_trials", "wall_clock_seconds",
                                     "llm_tokens", "concurrent_jobs", "max_repairs", "holdout_queries",
                                     "baseline_seconds"), 1),
        }

    def test_valid_configuration(self):
        self.assertEqual(validate_campaign(self.config), self.config)

    def test_invalid_values_are_rejected(self):
        for name, value in (("dataset_snapshot", " "), ("seed", True),
                            ("start_date", "2024-01-01"), ("end_date", "2024-02-30")):
            with self.subTest(name=name), self.assertRaises(ValueError):
                config = copy.deepcopy(self.config)
                config[name] = value
                validate_campaign(config)
        for value in (0, -1, True, None, float("nan"), float("inf")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                config = copy.deepcopy(self.config)
                config["budget"]["max_trials"] = value
                validate_campaign(config)

    def test_missing_budget_and_parallel_jobs(self):
        del self.config["budget"]["ram_mb"]
        self.config["budget"]["concurrent_jobs"] = 2
        with self.assertRaisesRegex(ValueError, "budget.ram_mb") as error:
            validate_campaign(self.config)
        self.assertIn("concurrent_jobs must be 1", str(error.exception))

    def test_json_rejects_nonstandard_nan(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "campaign.json"
            path.write_text(json.dumps({"seed": float("nan")}), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_campaign(path)


if __name__ == "__main__":
    unittest.main()
