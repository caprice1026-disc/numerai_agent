from contextlib import closing
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from meta_research import selection_run as selection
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


def exercise(root):
    base = root / "model-context.json"
    base.write_text(_json({"provider": "local_meter", "meter_backend": "fixture", "model": MODEL,
                           "effort": "low", "cli_version": "0.174.0"}), encoding="utf-8")
    worker = selection.WORKER.replace("from meta_research.selection_run import _worker",
                                      "from pathlib import Path\n"
                                      "sys.path.insert(0, str(Path.cwd() / 'tests'))\n"
                                      "from test_meta_metered_selection import fixture_worker as _worker")
    reports = {}
    with patch.object(selection, "WORKER", worker), closing(SuiteLedger(root / "suite.sqlite")) as ledger:
        context = selection.snapshot_context(base, root / "snapshot")
        for scenario in ("within-budget", "exceeds-budget"):
            cases = fixture_path("selection", scenario)
            confirm = fixture_path("confirmation", scenario + "-sealed")
            study = selection.register(ledger, cases, confirm, context, _digest("fixture holdout"))
            reports[scenario] = selection.run(ledger, study, cases, context, root / scenario)
            rows = ledger.connection.execute("SELECT stage, result FROM stages WHERE study_id=?", (study,)).fetchall()
            if rows != [("selection", None)]:
                raise ValueError("fixture selection changed the confirmation gate")
    return reports


@unittest.skipUnless(os.getenv("NUMERAI_TEST_META_PROVIDER") == "1", "local Codex provider integration is opt-in")
class MeteredSelectionTests(unittest.TestCase):
    def test_arms_share_their_own_budgets_and_exhaustion_stops_selection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            reports = exercise(root)
            matched = reports["within-budget"]
            self.assertEqual(matched["status"], "observed")
            self.assertFalse(matched["usage_complete"])
            self.assertEqual(len({row["provider_usage"]["response_id"] for row in matched["observations"]}), 4)
            for row in matched["observations"]:
                self.assertEqual(row["provider_usage"]["id"], row["provider_slot"])
                self.assertEqual(row["usage"]["total_tokens"], 44)
            expected = {"llm_tokens": 60000 - 2 * (37 + selection.METER_OUTPUT_LIMIT), "requests": 0}
            self.assertEqual(matched["metering"]["remaining"], {"control": expected, "candidate": expected})
            stopped = reports["exceeds-budget"]
            self.assertEqual(stopped["status"], "incomplete")
            self.assertEqual([row["status"] for row in stopped["observations"]], ["observed", "observed", "failed", "pending"])
            with closing(Registry(root / "exceeds-budget" / "provider.sqlite")) as registry:
                refused = registry.get_attempt(stopped["observations"][2]["provider_slot"])
                self.assertEqual(refused["result"], {"reason": "budget exceeded"})
                self.assertEqual(registry.connection.execute("SELECT COUNT(*) FROM budget_reservations").fetchone(), (2,))
