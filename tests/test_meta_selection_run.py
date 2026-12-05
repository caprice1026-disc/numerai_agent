from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from meta_research import selection_run
from meta_research.suite_ledger import SuiteLedger, _digest


def pack(name):
    cases, answers = [], {}
    for index in (1, 2):
        task = f"{name}-{index}"
        key = {"choice": "A", "salt": _digest(task)}
        cases.append({"id": task, "input": {"task": task}, "source_sha256": _digest({"origin": task}),
                      "rubric_sha256": _digest({"protocol": "exact choice v1", "key": key})})
        answers[task] = key
    return {"cases": cases, "answers": answers}


class SelectionRunTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.ledger = SuiteLedger(self.root / "ledger.sqlite")
        self.addCleanup(self.ledger.close)
        self.selection, self.confirmation = pack("selection"), pack("confirmation")
        self.context = dict(model="model", effort="low", provider="provider", cli_version="0.174.0")
        self.study = selection_run.register(self.ledger, self.selection, self.confirmation, self.context, "3" * 64)

    def test_only_selection_is_passed_and_observations_cannot_complete_it(self):
        calls = []

        def observe(entry, case, key, context, workspace, output, report, limit, timeout):
            calls.append((entry["method"], case["id"]))
            row = self.ledger.connection.execute("SELECT stage FROM stages WHERE study_id=?", (self.study,)).fetchone()
            self.assertEqual(row, ("selection",))
            self.assertEqual(key["choice"], "A")
            entry.update(status="observed", success=True, usage={"total_tokens": 100})

        with patch.object(selection_run, "_observe", side_effect=observe):
            report = selection_run.run(self.ledger, self.study, self.selection, self.context, self.root / "result")
        self.assertEqual(calls, [("control", "selection-1"), ("candidate", "selection-1"),
                                 ("candidate", "selection-2"), ("control", "selection-2")])
        self.assertEqual(report["status"], "observed")
        self.assertEqual(report["totals"]["control"]["observed_tokens"], 200)
        self.assertFalse(report["usage_complete"])
        self.assertFalse(report["eligible"])
        with self.assertRaisesRegex(ValueError, "completed selection"):
            self.ledger.reserve(self.study, "confirmation", self.confirmation["cases"])

    def test_changed_context_and_answer_key_are_rejected_before_reservation(self):
        with self.assertRaisesRegex(ValueError, "conditions differ"):
            selection_run.run(self.ledger, self.study, self.selection, dict(self.context, effort="high"), self.root / "ctx")
        self.selection["answers"]["selection-1"]["choice"] = "B"
        with self.assertRaisesRegex(ValueError, "frozen rubric"):
            selection_run.run(self.ledger, self.study, self.selection, self.context, self.root / "key")
        self.assertEqual(self.ledger.connection.execute("SELECT COUNT(*) FROM stages").fetchone(), (0,))

    def test_failed_attempt_stays_reserved_and_usage_remains_unknown(self):
        with patch.object(selection_run, "_observe", side_effect=TimeoutError) as observe:
            report = selection_run.run(self.ledger, self.study, self.selection, self.context, self.root / "timeout")
            observe.assert_called_once()
            with self.assertRaisesRegex(ValueError, "already reserved"):
                selection_run.run(self.ledger, self.study, self.selection, self.context, self.root / "retry")
            observe.assert_called_once()
        self.assertEqual(report["status"], "incomplete")
        self.assertEqual([entry["status"] for entry in report["observations"]], ["failed", "pending", "pending", "pending"])
        self.assertIsNone(report["observations"][0]["usage"])
