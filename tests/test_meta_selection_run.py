from pathlib import Path
import tempfile
from types import SimpleNamespace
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

    def test_effective_thread_configuration_is_checked_before_sending_case(self):
        entry = {"method": "control"}
        context = self.context
        case = self.selection["cases"][0]
        key = self.selection["answers"][case["id"]]
        with (patch.object(selection_run, "Codex") as client, patch.object(selection_run, "_verify_native_budget"),
              patch.object(selection_run, "run_turn") as turn):
            codex = client.return_value.__enter__.return_value
            codex.metadata = SimpleNamespace(serverInfo=SimpleNamespace(version=context["cli_version"]))
            thread = codex.thread_start.return_value
            thread.id = "synthetic-thread"
            thread.read.return_value.thread = SimpleNamespace(
                id=thread.id, model=context["model"], model_provider=context["provider"], turns=[],
                cli_version=context["cli_version"], reasoning_effort=SimpleNamespace(value="high"))
            with self.assertRaisesRegex(ValueError, "preflight model context"):
                selection_run._observe(entry, case, key, context, self.root / "workspace", self.root / "report.json",
                                       {}, selection_run.NATIVE_LIMIT, selection_run.TURN_SECONDS)
            turn.assert_not_called()
            options = codex.thread_start.call_args.kwargs
            self.assertEqual((options["model"], options["model_provider"], options["config"]),
                             (context["model"], context["provider"], {"model_reasoning_effort": context["effort"]}))
            self.assertNotIn("request_sha256", entry)

    def test_missing_notification_keeps_log_usage_without_validating_observation(self):
        entry = {"method": "control"}
        case = self.selection["cases"][0]
        key = self.selection["answers"][case["id"]]
        usage = {"total_tokens": 100}
        with (patch.object(selection_run, "Codex") as client, patch.object(selection_run, "_verify_native_budget"),
              patch.object(selection_run, "_verify_preflight", return_value=self.context),
              patch.object(selection_run, "verify_mcp_scope"), patch.object(selection_run, "verify_thread_identity"),
              patch.object(selection_run, "run_turn", return_value=SimpleNamespace(usage=None)),
              patch.object(selection_run, "_response", return_value={"choice": "A"}),
              patch.object(selection_run, "collect_tree", return_value=usage)):
            client.return_value.__enter__.return_value.thread_start.return_value.id = "synthetic-thread"
            with self.assertRaisesRegex(ValueError, "notification is missing"):
                selection_run._observe(entry, case, key, self.context, self.root / "workspace", self.root / "report.json",
                                       {}, selection_run.NATIVE_LIMIT, selection_run.TURN_SECONDS)
        self.assertEqual(entry["usage"], usage)
        self.assertIsNone(entry["sdk_usage"])
        self.assertNotIn("success", entry)
