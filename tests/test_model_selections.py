from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import hashlib
import json
from pathlib import Path
import tempfile
from threading import Barrier
import unittest

from registry.model_selections import ModelSelections
from registry.store import Registry


RESEARCH = "research_winner"
LIVE = "live_champion"


@contextmanager
def writer(selections):
    connection = selections.connection
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield
        connection.execute("COMMIT")
    except BaseException:
        connection.execute("ROLLBACK")
        raise


class ModelSelectionsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "registry.sqlite"
        registry = Registry(self.path)
        self.addCleanup(registry.close)
        self.selections = ModelSelections(registry)

    def append(self, role, scope, event_id, previous=None, *, evidence=None):
        if evidence is None:
            evidence = {"candidate": event_id}
        with writer(self.selections):
            return self.selections._append(role, scope, event_id, previous, evidence)

    def test_roles_and_scopes_have_independent_current_events(self):
        self.assertIsNone(self.selections.current(RESEARCH, "shared"))
        self.assertEqual(self.selections.history(LIVE, "shared"), [])
        self.assertIsNone(self.selections.get_event("missing"))

        research = self.append(RESEARCH, "shared", "research-z")
        live = self.append(LIVE, "shared", "live-1")
        separate = self.append(RESEARCH, "separate", "research-separate")
        successor = self.append(RESEARCH, "shared", "research-a", research["event_id"])
        self.assertEqual(self.selections.current(RESEARCH, "shared"), successor)
        self.assertEqual(self.selections.current(LIVE, "shared"), live)
        self.assertEqual(self.selections.current(RESEARCH, "separate"), separate)
        self.assertEqual(self.selections.history(RESEARCH, "shared"), [research, successor])
        self.assertEqual(self.selections.history(LIVE, "shared"), [live])
        self.assertEqual(self.selections.get_event("research-z"), research)
        self.assertEqual(successor["previous_event_id"], "research-z")
        self.assertIsNone(live["previous_event_id"])
        self.assertIsNone(separate["previous_event_id"])

    def test_exact_retry_of_old_event_leaves_successor_and_database_unchanged(self):
        evidence = {"model": "合成モデル", "checks": {"policy": "b" * 64, "receipt": "a" * 64}}
        first = self.append(RESEARCH, "scope", "first", evidence=evidence)
        second = self.append(RESEARCH, "scope", "second", "first")
        self.assertEqual(set(first), {"role", "scope", "event_id", "previous_event_id", "evidence", "sha256", "created_at"})
        self.assertEqual(first["evidence"], evidence)
        committed = {key: value for key, value in first.items() if key != "sha256"}
        canonical = json.dumps(committed, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        self.assertEqual(first["sha256"], hashlib.sha256(canonical.encode("utf-8")).hexdigest())
        self.assertNotEqual(first["sha256"], second["sha256"])
        before = self.path.read_bytes()

        reordered = {"checks": {"receipt": "a" * 64, "policy": "b" * 64}, "model": "合成モデル"}
        self.assertEqual(self.append(RESEARCH, "scope", "first", evidence=reordered), first)
        with self.assertRaisesRegex(ValueError, "event|different|immutable"):
            self.append(RESEARCH, "scope", "first", evidence=dict(evidence, model="replacement"))
        with self.assertRaisesRegex(ValueError, "event|different|immutable"):
            self.append(RESEARCH, "scope", "first", "second", evidence=evidence)
        with self.assertRaisesRegex(ValueError, "event|different|immutable"):
            self.append(LIVE, "scope", "first", evidence=evidence)
        with self.assertRaisesRegex(ValueError, "previous|stale|changed"):
            self.append(RESEARCH, "scope", "stale", "first")

        self.assertIsNone(self.selections.get_event("stale"))
        read = self.selections.get_event("first")
        read["evidence"]["model"] = "edited-result"
        self.assertEqual(self.selections.get_event("first"), first)
        self.assertEqual(self.selections.current(RESEARCH, "scope"), second)
        self.assertEqual(self.selections.history(RESEARCH, "scope"), [first, second])
        self.assertEqual(self.path.read_bytes(), before)

    def test_append_requires_a_writer_transaction(self):
        before = self.path.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "transaction"):
            self.selections._append(LIVE, "scope", "unbound", None, {"candidate": "fixture"})
        self.assertIsNone(self.selections.get_event("unbound"))
        self.assertEqual(self.path.read_bytes(), before)

    def test_two_writers_cannot_append_after_the_same_predecessor(self):
        first = self.append(LIVE, "scope", "first")
        ready = Barrier(2, timeout=10)

        def update(event_id):
            with closing(Registry(self.path)) as registry:
                selections = ModelSelections(registry)
                previous = selections.current(LIVE, "scope")["event_id"]
                ready.wait()
                try:
                    with writer(selections):
                        event = selections._append(LIVE, "scope", event_id, previous, {"candidate": event_id})
                    return event, None
                except ValueError as exc:
                    return None, str(exc)

        with ThreadPoolExecutor(max_workers=2) as pool:
            left = pool.submit(update, "left")
            right = pool.submit(update, "right")
            results = (left.result(timeout=15), right.result(timeout=15))
        accepted, = [event for event, _ in results if event is not None]
        rejected, = [reason for _, reason in results if reason is not None]
        self.assertRegex(rejected, "previous|stale|changed")
        self.assertEqual(accepted["previous_event_id"], "first")
        self.assertEqual(self.selections.history(LIVE, "scope"), [first, accepted])
        self.assertEqual(self.selections.current(LIVE, "scope"), accepted)
        loser, = {"left", "right"} - {accepted["event_id"]}
        self.assertIsNone(self.selections.get_event(loser))
