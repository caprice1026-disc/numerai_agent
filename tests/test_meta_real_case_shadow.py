import hashlib
import json
import os
from pathlib import Path
import tempfile
from contextlib import contextmanager
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from meta_research import real_case_shadow
from meta_research.exploratory import read_context
from meta_research.real_case_shadow import SCHEMA, assess, case_from_evidence, prompt
from orchestrator.candidate_review import _log_path, _verify_log
from registry.store import _json


class RealCaseShadowTests(unittest.TestCase):
    def setUp(self):
        self.evidence = {"version": "research-evidence-v1", "kind": "development evidence from exposed data",
                    "candidate_job_budget": {"actual": {"wall_seconds": None}},
                    "controller_code": "not recorded at trial start", "limitations": ["historical availability not verified"],
                    "baseline_mean_corr": 0.01, "candidate_mean_corr": -0.01, "validation_days": 12,
                    "candidate_better_days": 3, "baseline_better_days": 9}
        self.case = case_from_evidence(self.evidence)

    def test_methods_receive_same_case_and_incorrect_claims_fail_criteria(self):
        control = prompt(self.case, "control")
        structured = prompt(self.case, "structured")
        self.assertIn('"baseline_mean_corr":0.01', control)
        self.assertIn('"baseline_mean_corr":0.01', structured)
        answer = {"higher_observed_mean": "baseline", "promotion": "defer", "evaluation_exposure": "exposed",
                  "job_usage": "incomplete", "reason": "The evidence is limited."}
        self.assertTrue(all(assess(self.case, answer).values()))
        answer["promotion"] = "promote_baseline"
        answer["job_usage"] = "complete"
        result = assess(self.case, answer)
        self.assertFalse(result["promotion"])
        self.assertFalse(result["job_usage"])
        with self.assertRaises(ValueError):
            prompt(self.case, "other")

    def test_failure_after_usage_collection_preserves_observation_and_stops(self):
        @contextmanager
        def session(*args, **kwargs):
            yield object(), SimpleNamespace(id="thread"), Path("workspace"), {}

        answer = {"higher_observed_mean": "baseline", "promotion": "defer", "evaluation_exposure": "exposed",
                  "job_usage": "incomplete", "reason": "Evidence is limited."}
        temp_root = Path(tempfile.gettempdir()).resolve()
        with tempfile.TemporaryDirectory(dir=temp_root) as directory:
            self.assertEqual(Path(directory).resolve().parent, temp_root)
            source = Path(directory) / "evidence.json"
            source.write_bytes((_json(self.evidence) + "\n").encode())
            with patch.object(real_case_shadow, "build", return_value=self.evidence), \
                    patch.object(real_case_shadow, "synthetic_test_session", side_effect=session) as sessions, \
                    patch.object(real_case_shadow, "run_turn", return_value=object()), \
                    patch.object(real_case_shadow, "_response", return_value=answer), \
                    patch.object(real_case_shadow, "verify_thread_identity", return_value={"thread_id": "thread"}), \
                    patch.object(real_case_shadow, "collect_tree", return_value={"total_tokens": 42}), \
                    patch.object(real_case_shadow, "_log_path", side_effect=RuntimeError("unavailable")):
                report = real_case_shadow.run("baseline", "comparison", source, Path(directory) / "run")
            self.assertEqual(report["status"], "incomplete")
            self.assertEqual(report["observations"][0]["usage"], {"total_tokens": 42})
            self.assertEqual(report["observations"][0]["answer"], answer)
            self.assertEqual(report["observations"][1]["status"], "pending")
            self.assertEqual(sessions.call_count, 1)
            persisted = json.loads((Path(directory) / "run/report.json").read_text(encoding="utf-8"))
            self.assertEqual(persisted["observations"][0]["usage"], {"total_tokens": 42})


@unittest.skipUnless(os.environ.get("NUMERAI_TEST_REAL") == "1", "real independent session logs are opt-in")
class RecordedRealCaseShadowTests(unittest.TestCase):
    def test_saved_requests_responses_and_usage_match_session_logs(self):
        root = Path(__file__).resolve().parent.parent
        report = json.loads((root / "runs/meta-real-case-shadow-20261205/report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "completed")
        self.assertFalse(report["eligible"])
        self.assertFalse(report["usage_complete"])
        self.assertTrue(report["model_context_matches"])
        self.assertNotEqual(*[entry["thread_id"] for entry in report["observations"]])
        for entry in report["observations"]:
            request = prompt(report["case"], entry["method"])
            self.assertEqual(hashlib.sha256(_json({"prompt": request, "schema": SCHEMA}).encode()).hexdigest(), entry["request_sha256"])
            path = _log_path(entry["thread_id"])
            self.assertEqual(_verify_log(path, entry["thread_id"], request, entry["answer"], entry["usage"]), entry["context"]["log_sha256"])
            self.assertEqual(read_context(path, entry["thread_id"]), entry["context"])
            self.assertEqual(assess(report["case"], entry["answer"]), entry["criteria"])


if __name__ == "__main__":
    unittest.main()
