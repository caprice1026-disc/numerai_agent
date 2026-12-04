from pathlib import Path
import sqlite3
import tempfile
import unittest

from memory.store import Memory
from registry.store import Registry


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.registry = Registry(Path(self.directory.name) / "registry.sqlite")
        self.addCleanup(self.registry.close)
        self.memory = Memory(self.registry)
        self.registry.register_trial("trial", {"hypothesis": "test"})
        file = Path(self.directory.name) / "metrics"
        file.write_text("{}", encoding="utf-8")
        self.registry.register_artifact("research", "trial", "metrics", file, "research")
        self.registry.register_artifact("protected", "trial", "metrics", file, "protected")
        self.memory.add_digest("digest", "trial", "research", "Observed result")

    def test_lesson_requires_evidence_and_matches_conditions(self):
        args = ("lesson", 1, "Regularization helped", {"target": "jupiter"}, ["digest"], [], "tentative")
        self.memory.add_lesson(*args)
        self.memory.add_lesson(*args)
        result = self.memory.search_lessons({"target": "jupiter"}, "regularization")
        self.assertEqual(result[0]["evidence"], ["digest"])
        self.assertEqual(self.memory.get_digest("digest")["trial_id"], "trial")
        self.assertEqual(self.memory.get_digest("digest")["artifact_id"], "research")
        self.assertEqual(self.memory.search_lessons({"target": "other"}), [])
        self.memory.add_lesson("lesson", 2, "Later invalidation", {"target": "jupiter"}, ["digest"], [], "invalidated")
        self.assertEqual(self.memory.search_lessons({"target": "jupiter"}), [])

    def test_protected_artifact_and_missing_evidence_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "research visibility"):
            self.memory.add_digest("bad", "trial", "protected", "hidden")
        with self.assertRaises(sqlite3.IntegrityError):
            self.memory.add_lesson("bad", 1, "Claim", {"target": "jupiter"}, ["missing"], [], "tentative")
        self.assertEqual(self.memory.search_lessons({"target": "jupiter"}), [])


if __name__ == "__main__":
    unittest.main()
