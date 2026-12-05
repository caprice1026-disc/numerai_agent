from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from meta_research import selection_run as selection
from meta_research.selection_audit import audit_selection
from meta_research.suite_ledger import SuiteLedger, _digest
from registry.store import Registry, _json
from test_meta_response_meter import FixtureProvider, MODEL, response


class SelectionProvider(FixtureProvider):
    def count(self, body, request_id):
        tokens = super().count(body, request_id)
        prompt, = [part["text"] for item in body["input"] if item["role"] == "user" for part in item["content"]
                   if part["text"].startswith(selection.INSTRUCTIONS)]
        case = json.loads(prompt.split("\nCase data:\n", 1)[1])
        return 59900 if case.get("tag") == "exceeds-budget" else tokens

    def generate(self, body, request_id):
        self.output = response(answer={"choice": "A"}, response_id="resp_" + request_id)
        return super().generate(body, request_id)


def fixture_worker(request_file):
    selection._worker(request_file, fixture_upstream=SelectionProvider())


def fixture_path(stage, key):
    cases, answers = [], {}
    for index in (1, 2):
        task = f"{stage}-{index}"
        answer = {"choice": "A", "salt": _digest([task, key])}
        cases.append({"id": task, "input": {"case": task, "tag": key if index == 2 else key + "-first"},
                      "source_sha256": _digest([key, task]),
                      "rubric_sha256": _digest({"protocol": "exact choice v1", "key": answer})})
        answers[task] = answer
    return {"cases": cases, "answers": answers}


def exercise(root, *, image=None):
    base = root / "model-context.json"
    model_context = {"provider": "local_meter", "meter_backend": "fixture", "model": MODEL,
                     "effort": "low", "cli_version": "0.174.0"}
    if image is not None:
        model_context["isolation_image"] = image
    base.write_text(_json(model_context), encoding="utf-8")
    worker = selection.WORKER.replace("from meta_research.selection_run import _worker",
                                      "from pathlib import Path\n"
                                      "sys.path.insert(0, str(Path.cwd() / 'tests'))\n"
                                      "from test_meta_metered_selection import fixture_worker as _worker")
    reports = {}
    with patch.object(selection, "WORKER", worker), closing(SuiteLedger(root / "suite.sqlite")) as ledger:
        context = selection.snapshot_context(base, root / "snapshot")
        contexts = {"within-budget": context, "exceeds-budget": context}
        if image is not None:
            contexts["wrong-template"] = dict(context, wire_template_sha256=_digest("different provider input"))
        for scenario, registered_context in contexts.items():
            cases = fixture_path("selection", scenario)
            confirm = fixture_path("confirmation", scenario + "-sealed")
            study = selection.register(ledger, cases, confirm, registered_context, _digest("fixture holdout"))
            reports[scenario] = selection.run(ledger, study, cases, registered_context, root / scenario)
            rows = ledger.connection.execute("SELECT stage, result FROM stages WHERE study_id=?", (study,)).fetchall()
            if rows != [("selection", None)]:
                raise ValueError("fixture selection changed the confirmation gate")
    return reports


class MeteredSelectionTests(unittest.TestCase):
    def _assert_budget_outcomes(self, root, reports):
        matched = reports["within-budget"]
        self.assertEqual(matched["status"], "observed")
        self.assertFalse(matched["usage_complete"])
        self.assertFalse(matched["eligible"])
        self.assertEqual(len({row["provider_usage"]["response_id"] for row in matched["observations"]}), 4)
        for row in matched["observations"]:
            self.assertEqual(row["provider_usage"]["id"], row["provider_slot"])
            self.assertEqual(row["provider_usage"]["total_tokens"], 44)
        expected = {"llm_tokens": 60000 - 2 * (37 + selection.METER_OUTPUT_LIMIT), "requests": 0}
        self.assertEqual(matched["metering"]["remaining"], {"control": expected, "candidate": expected})
        stopped = reports["exceeds-budget"]
        self.assertEqual(stopped["status"], "incomplete")
        self.assertEqual([row["status"] for row in stopped["observations"]], ["observed", "observed", "failed", "pending"])
        with closing(Registry(root / "exceeds-budget" / "provider.sqlite")) as registry:
            refused = registry.get_attempt(stopped["observations"][2]["provider_slot"])
            self.assertEqual(refused["result"], {"reason": "budget exceeded"})
            self.assertEqual(registry.connection.execute("SELECT COUNT(*) FROM budget_reservations").fetchone(), (2,))

    @unittest.skipUnless(os.getenv("NUMERAI_TEST_META_PROVIDER") == "1", "local Codex provider integration is opt-in")
    def test_arms_share_their_own_budgets_and_exhaustion_stops_selection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            reports = exercise(root)
            self._assert_budget_outcomes(root, reports)
            for row in reports["within-budget"]["observations"]:
                self.assertEqual(row["usage"]["total_tokens"], 44)

    @unittest.skipUnless(os.getenv("NUMERAI_TEST_META_ISOLATION_IMAGE"), "fixed Linux SDK image is opt-in")
    def test_linux_isolation_preserves_budgets_and_refuses_unexpected_provider_input(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            reports = exercise(root, image=os.environ["NUMERAI_TEST_META_ISOLATION_IMAGE"])
            context = json.loads((root / "snapshot" / "context.json").read_bytes())
            self.assertRegex(context["wire_template_sha256"], r"^[a-f0-9]{64}$")
            self._assert_budget_outcomes(root, reports)
            self._assert_independent_audit(root, context, reports["within-budget"])
            for report in reports.values():
                for row in report["observations"]:
                    if row["status"] == "observed":
                        self.assertIs(row["container_exit_confirmed"], True)
            refused = reports["wrong-template"]
            self.assertEqual(refused["status"], "incomplete")
            self.assertEqual([row["status"] for row in refused["observations"]], ["failed", "pending", "pending", "pending"])
            with closing(Registry(root / "wrong-template" / "provider.sqlite")) as registry:
                self.assertEqual(registry.connection.execute(
                    "SELECT COUNT(*) FROM attempts WHERE stage='provider-request'").fetchone(), (0,))
                self.assertEqual(registry.connection.execute("SELECT COUNT(*) FROM budget_reservations").fetchone(), (0,))

    def _assert_independent_audit(self, root, context, report):
        directory = root / "within-budget"
        suite_path = root / "suite.sqlite"
        provider_path = directory / "provider.sqlite"
        before = (suite_path.read_bytes(), provider_path.read_bytes())
        selection_pack = fixture_path("selection", "within-budget")
        args = (suite_path, report["study_id"], selection_pack, context, directory)
        audited = audit_selection(*args)
        self.assertEqual(audited["status"], "reconciled")
        self.assertEqual(audited["candidate_gain"], 0)
        self.assertFalse(audited["usage_complete"])
        self.assertFalse(audited["eligible"])
        self.assertFalse(audited["confirmation_reserved"])
        for arm in audited["totals"].values():
            self.assertEqual((arm["trials"], arm["successes"], arm["observed_tokens"]), (2, 2, 88))
        self.assertEqual(before, (suite_path.read_bytes(), provider_path.read_bytes()))

        report_path = directory / "report.json"
        raw_report = report_path.read_bytes()
        changed_report = json.loads(raw_report)
        changed_report["observations"][0]["success"] = False
        report_path.write_text(_json(changed_report), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "scoring"):
            audit_selection(*args)
        report_path.write_bytes(raw_report)

        boundary = directory / "workspaces" / "1" / "boundary.json"
        original_boundary = boundary.read_bytes()
        boundary.write_bytes(original_boundary + b" ")
        with self.assertRaisesRegex(ValueError, "Docker record differs"):
            audit_selection(*args)
        boundary.write_bytes(original_boundary)

        log = directory / "workspaces" / "1" / "session.jsonl"
        original_log = log.read_bytes()
        log.write_bytes(original_log + b" ")
        with self.assertRaises(ValueError):
            audit_selection(*args)
        log.write_bytes(original_log)

        changed_report = json.loads(raw_report)
        row = changed_report["observations"][0]
        substitute = {"choice": "B"}
        events = [json.loads(line) for line in original_log.splitlines()]
        for event in events:
            if event["type"] == "event_msg" and event["payload"].get("type") == "task_complete":
                event["payload"]["last_agent_message"] = _json(substitute)
        changed_log = ("\n".join(_json(event) for event in events) + "\n").encode("utf-8")
        row.update(answer=substitute, success=False)
        row["context"]["log_sha256"] = hashlib.sha256(changed_log).hexdigest()
        log.write_bytes(changed_log)
        report_path.write_text(_json(changed_report), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "answer differs from the provider receipt"):
            audit_selection(*args)
        log.write_bytes(original_log)
        report_path.write_bytes(raw_report)

        with closing(Registry(provider_path)) as registry:
            registry.connection.execute("UPDATE budget_evidence SET evidence_sha256=? WHERE reservation_id=?",
                                        ("7" * 64, report["observations"][0]["provider_slot"]))
        with self.assertRaisesRegex(ValueError, "reservation or usage evidence"):
            audit_selection(*args)
