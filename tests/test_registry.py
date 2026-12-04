from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import tempfile
import sqlite3
import unittest

from registry.store import Registry
from registry.artifacts import store_file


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

    def test_content_addressed_copy_is_idempotent_and_detects_corruption(self):
        source = Path(self.directory.name) / "source"
        source.write_bytes(b"original")
        root = Path(self.directory.name) / "artifacts"
        first = store_file(source, root)
        self.assertEqual(first, store_file(source, root))
        source.write_bytes(b"different")
        second = store_file(source, root)
        self.assertNotEqual(first["sha256"], second["sha256"])
        Path(first["path"]).write_bytes(b"corrupted")
        source.write_bytes(b"original")
        with self.assertRaisesRegex(ValueError, "does not match"):
            store_file(source, root)
        self.assertEqual(len(list(root.glob(".pending-*"))), 0)

    def test_attempt_reservation_survives_restart_and_prevents_duplicate_launch(self):
        self.registry.register_trial("t1", {"hypothesis": "test"})
        self.registry.reserve_attempt("a1", "request-1", "t1", "train", "job-1")
        reopened = Registry(self.path)
        try:
            self.assertEqual(reopened.get_attempt("a1")["external_job_id"], "job-1")
            reopened.reserve_attempt("a1", "request-1", "t1", "train", "job-1")
            with self.assertRaises(sqlite3.IntegrityError):
                reopened.reserve_attempt("a2", "request-2", "t1", "train", "job-2")
            reopened.start_attempt("a1", "job-1")
            reopened.start_attempt("a1", "job-1")
            reopened.finish_attempt("a1", "failed", {"reason": "timeout"})
            reopened.finish_attempt("a1", "failed", {"reason": "timeout"})
            reopened.reserve_attempt("a2", "request-2", "t1", "train", "job-2")
            self.assertEqual(reopened.get_attempt("a1")["status"], "failed")
            self.assertEqual(reopened.get_attempt("a2")["status"], "reserved")
        finally:
            reopened.close()


if __name__ == "__main__":
    unittest.main()
