from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import tempfile
import unittest

from registry.store import Registry


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "registry.sqlite"
        self.registry = Registry(self.path)
        self.addCleanup(self.registry.close)

    def test_registration_and_events_survive_retry_and_restart(self):
        self.registry.register_trial("t1", {"hypothesis": "test", "seed": 7})
        self.registry.register_trial("t1", {"seed": 7, "hypothesis": "test"})
        self.registry.transition("t1", "start-1", "running", {})
        self.registry.transition("t1", "start-1", "running", {})
        self.registry.transition("t1", "failure-1", "failed", {"reason": "timeout"})
        with self.assertRaisesRegex(ValueError, "different"):
            self.registry.transition("t1", "failure-1", "failed", {"reason": "other"})
        self.registry.transition("t1", "retry-1", "running", {"attempt": 2})
        self.registry.transition("t1", "reject-1", "rejected", {"reason": "weak"})
        with self.assertRaisesRegex(ValueError, "invalid transition"):
            self.registry.transition("t1", "restart", "running", {})
        reopened = Registry(self.path)
        try:
            self.assertEqual(reopened.get_trial("t1")["state"], "rejected")
            self.assertEqual([event["new_state"] for event in reopened.events("t1")],
                             ["planned", "running", "failed", "running", "rejected"])
        finally:
            reopened.close()

    def test_conflicting_registration_and_nonfinite_values_are_rejected(self):
        self.registry.register_trial("t1", {"seed": 1})
        with self.assertRaises(ValueError):
            self.registry.register_trial("t1", {"seed": 2})
        with self.assertRaises(ValueError):
            self.registry.register_trial("t2", {"metric": float("nan")})
        self.assertEqual(len(self.registry.events("t1")), 1)

    def test_artifact_verification_detects_mutation_and_missing_file(self):
        self.registry.register_trial("t1", {"hypothesis": "test"})
        artifact = Path(self.directory.name) / "metrics.json"
        artifact.write_text("{}", encoding="utf-8")
        self.registry.register_artifact("a1", "t1", "metrics", artifact, "research")
        self.registry.register_artifact("a1", "t1", "metrics", artifact, "research")
        self.assertTrue(self.registry.verify_artifact("a1"))
        artifact.write_text('{"changed":true}', encoding="utf-8")
        self.assertFalse(self.registry.verify_artifact("a1"))
        with self.assertRaises(ValueError):
            self.registry.register_artifact("a1", "t1", "metrics", artifact, "research")
        artifact.unlink()
        self.assertFalse(self.registry.verify_artifact("a1"))

    def test_concurrent_retries_create_one_event(self):
        self.registry.register_trial("t1", {"hypothesis": "test"})

        def start():
            registry = Registry(self.path)
            try:
                registry.transition("t1", "start", "running", {})
            finally:
                registry.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            list(executor.map(lambda _: start(), range(2)))
        self.assertEqual(len(self.registry.events("t1")), 2)
        self.assertEqual(self.registry.get_trial("t1")["state"], "running")


if __name__ == "__main__":
    unittest.main()
