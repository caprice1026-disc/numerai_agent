from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from orchestrator.toy_campaign import run
from registry.store import Registry


class ToyCampaignTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name)

    def test_end_to_end_and_cached_repeat(self):
        first = run(self.path)
        self.assertLess(first["mean_difference"], 0)
        with patch("orchestrator.toy_campaign.train_predict", side_effect=AssertionError("must not retrain")):
            second = run(self.path)
        self.assertEqual(first, second)
        registry = Registry(self.path / "registry.sqlite")
        try:
            self.assertEqual(registry.get_trial("synthetic-v1")["state"], "succeeded")
            self.assertEqual(registry.get_attempt("toy-attempt")["status"], "succeeded")
            self.assertTrue(registry.verify_artifact("toy-metrics"))
        finally:
            registry.close()

    def test_failure_is_recorded_and_not_silently_retried(self):
        with patch("orchestrator.toy_campaign.train_predict", side_effect=ValueError("injected failure")):
            with self.assertRaisesRegex(ValueError, "injected"):
                run(self.path)
        registry = Registry(self.path / "registry.sqlite")
        try:
            self.assertEqual(registry.get_trial("synthetic-v1")["state"], "failed")
            self.assertEqual(registry.get_attempt("toy-attempt")["status"], "failed")
        finally:
            registry.close()
        with self.assertRaisesRegex(RuntimeError, "cannot be restarted"):
            run(self.path)

    def test_recovers_completed_attempt_without_retraining(self):
        with patch("orchestrator.toy_campaign.Budget.settle", side_effect=RuntimeError("controller stopped")):
            with self.assertRaisesRegex(RuntimeError, "controller stopped"):
                run(self.path)
        registry = Registry(self.path / "registry.sqlite")
        try:
            self.assertEqual(registry.get_trial("synthetic-v1")["state"], "running")
            self.assertEqual(registry.get_attempt("toy-attempt")["status"], "succeeded")
        finally:
            registry.close()
        with patch("orchestrator.toy_campaign.train_predict", side_effect=AssertionError("must not retrain")):
            self.assertLess(run(self.path)["mean_difference"], 0)

    def test_recovers_if_controller_stops_before_attempt_reservation(self):
        with patch("orchestrator.toy_campaign.Registry.reserve_attempt", side_effect=RuntimeError("controller stopped")):
            with self.assertRaisesRegex(RuntimeError, "controller stopped"):
                run(self.path)
        self.assertLess(run(self.path)["mean_difference"], 0)

    def test_cached_result_detects_missing_artifact(self):
        run(self.path)
        registry = Registry(self.path / "registry.sqlite")
        try:
            Path(registry.get_artifact("toy-metrics")["path"]).unlink()
        finally:
            registry.close()
        with self.assertRaisesRegex(RuntimeError, "missing or changed artifact"):
            run(self.path)


if __name__ == "__main__":
    unittest.main()
