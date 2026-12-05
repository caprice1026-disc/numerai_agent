from pathlib import Path
import tempfile
import time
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
        self.context = dict(model="model", effort="low", provider="provider", cli_version="0.174.0",
                            instruction_sources_sha256="b" * 64, initial_input_sha256="a" * 64)
        self.study = selection_run.register(self.ledger, self.selection, self.confirmation, self.context, "3" * 64)

    def test_only_selection_is_passed_and_observations_cannot_complete_it(self):
        calls = []

        def observe(entry, case, context, workspace, output, limit, deadline):
            calls.append((entry["method"], case["id"]))
            row = self.ledger.connection.execute("SELECT stage FROM stages WHERE study_id=?", (self.study,)).fetchone()
            self.assertEqual(row, ("selection",))
            entry.update(status="observed", answer={"choice": "A"}, usage={"total_tokens": 100})

        with patch.object(selection_run, "_bounded_observe", side_effect=observe):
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
        changed = dict(self.context, initial_input_sha256="c" * 64)
        with self.assertRaisesRegex(ValueError, "conditions differ"):
            selection_run.run(self.ledger, self.study, self.selection, changed, self.root / "changed-input")
        self.selection["answers"]["selection-1"]["choice"] = "B"
        with self.assertRaisesRegex(ValueError, "frozen rubric"):
            selection_run.run(self.ledger, self.study, self.selection, self.context, self.root / "key")
        self.assertEqual(self.ledger.connection.execute("SELECT COUNT(*) FROM stages").fetchone(), (0,))

    def test_failed_attempt_stays_reserved_and_usage_remains_unknown(self):
        with patch.object(selection_run, "_bounded_observe", side_effect=TimeoutError) as observe:
            report = selection_run.run(self.ledger, self.study, self.selection, self.context, self.root / "timeout")
            observe.assert_called_once()
            with self.assertRaisesRegex(ValueError, "already reserved"):
                selection_run.run(self.ledger, self.study, self.selection, self.context, self.root / "retry")
            observe.assert_called_once()
        self.assertEqual(report["status"], "incomplete")
        self.assertEqual([entry["status"] for entry in report["observations"]],
                         ["deadline_exceeded", "pending", "pending", "pending"])
        self.assertIsNone(report["observations"][0]["usage"])

    def test_timeout_retains_checkpoint_usage_and_ignores_late_success(self):
        def run_worker(command, deadline):
            job = selection_run._read(command[-1])
            self.assertNotIn("answer_key", job)
            selection_run._write(Path(job["checkpoint"]), {"status": "observed", "answer": {"choice": "A"},
                                                           "usage": {"total_tokens": 100}})
            raise TimeoutError()

        with patch.object(selection_run, "run_deadlined", side_effect=run_worker) as worker:
            report = selection_run.run(self.ledger, self.study, self.selection, self.context, self.root / "late")
            worker.assert_called_once()
        first, *remaining = report["observations"]
        self.assertEqual(first["status"], "deadline_exceeded")
        self.assertNotIn("success", first)
        self.assertEqual(report["totals"]["control"]["observed_tokens"], 100)
        self.assertTrue(all(entry["status"] == "pending" for entry in remaining))
        self.assertFalse((self.root / "late" / "checkpoints" / "1-request.json").exists())
        with self.assertRaisesRegex(ValueError, "completed selection"):
            self.ledger.reserve(self.study, "confirmation", self.confirmation["cases"])

    def test_effective_thread_configuration_is_checked_before_sending_case(self):
        entry = {"method": "control"}
        context = self.context
        case = self.selection["cases"][0]
        with (patch.object(selection_run, "Codex") as client, patch.object(selection_run, "_verify_native_budget"),
              patch.object(selection_run, "run_turn") as turn):
            codex = client.return_value.__enter__.return_value
            codex.metadata = SimpleNamespace(serverInfo=SimpleNamespace(version=context["cli_version"]))
            codex._client.thread_start.return_value = SimpleNamespace(
                thread=SimpleNamespace(id="synthetic-thread", cli_version=context["cli_version"], turns=[]),
                model=context["model"], model_provider=context["provider"], reasoning_effort=SimpleNamespace(value="high"))
            with self.assertRaisesRegex(ValueError, "preflight model context"):
                selection_run._observe(entry, case, context, self.root / "workspace", self.root / "report.json",
                                       selection_run.NATIVE_LIMIT, time.monotonic() + selection_run.TURN_SECONDS)
            turn.assert_not_called()
            options = codex._client.thread_start.call_args.args[0]
            self.assertEqual((options.model, options.model_provider, options.config),
                             (context["model"], context["provider"], {"model_reasoning_effort": context["effort"]}))
            self.assertNotIn("request_sha256", entry)

    def test_source_mismatch_refuses_case_before_sending(self):
        entry = {"method": "control"}
        case = self.selection["cases"][0]
        with (patch.object(selection_run, "Codex"), patch.object(selection_run, "_verify_native_budget"),
              patch.object(selection_run, "_verify_preflight"), patch.object(selection_run, "run_turn") as turn,
              patch.object(selection_run, "instruction_sources_sha256", return_value="c" * 64)):
            with self.assertRaisesRegex(ValueError, "instruction sources differ"):
                selection_run._observe(entry, case, self.context, self.root / "workspace", self.root / "report.json",
                                       selection_run.NATIVE_LIMIT, time.monotonic() + selection_run.TURN_SECONDS)
            turn.assert_not_called()
        self.assertEqual(entry["instruction_sources_sha256"], "c" * 64)
        self.assertNotIn("request_sha256", entry)

    def test_missing_notification_keeps_log_usage_without_validating_observation(self):
        entry = {"method": "control"}
        case = self.selection["cases"][0]
        usage = {"total_tokens": 100}
        with (patch.object(selection_run, "Codex") as client, patch.object(selection_run, "_verify_native_budget"),
              patch.object(selection_run, "_verify_preflight", return_value=self.context),
              patch.object(selection_run, "verify_mcp_scope"), patch.object(selection_run, "verify_thread_identity", return_value={}),
              patch.object(selection_run, "instruction_sources_sha256", return_value=self.context["instruction_sources_sha256"]),
              patch.object(selection_run, "run_turn", return_value=SimpleNamespace(usage=None, id="synthetic-turn")),
              patch.object(selection_run, "_response", return_value={"choice": "A"}),
              patch.object(selection_run, "collect_tree", return_value=usage)):
            client.return_value.__enter__.return_value._client.thread_start.return_value.thread.id = "synthetic-thread"
            with self.assertRaisesRegex(ValueError, "notification is missing"):
                selection_run._observe(entry, case, self.context, self.root / "workspace", self.root / "report.json",
                                       selection_run.NATIVE_LIMIT, time.monotonic() + selection_run.TURN_SECONDS)
        self.assertEqual(entry["usage"], usage)
        self.assertIsNone(entry["sdk_usage"])
        self.assertNotIn("success", entry)
