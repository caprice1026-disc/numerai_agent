import json
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest

import cloudpickle
import lightgbm
import numpy as np
import pandas as pd

from deployment import package, predict
from evaluation.candidate import CandidateFiles
from evaluation.holdout import HoldoutLedger
from orchestrator.candidate_review import _log_path, _verify_log, request, summarize
from registry.store import Registry


class IndependentReviewTests(unittest.TestCase):
    def test_log_must_match_request_response_and_recorded_usage(self):
        thread_id = "00000000-0000-0000-0000-000000000001"
        summary = {"candidate_id": "a" * 64, "training_data_vintage": "unknown"}
        prompt = request(summary)
        response = {"candidate_id": "a" * 64, "decision": "insufficient", "reason": "unknown vintage"}
        usage = {"input_tokens": 10, "cached_input_tokens": 0, "output_tokens": 2,
                 "reasoning_output_tokens": 0, "total_tokens": 12}
        events = [
            {"type": "session_meta", "payload": {"id": thread_id}},
            {"type": "response_item", "payload": {"role": "user", "content": [{"type": "input_text", "text": prompt}]}},
            {"type": "token_usage_record", "payload": {"thread_id": thread_id, "turn_id": "turn", "response_id": "response",
             "usage": usage, "thread_token_usage": usage, "turn_token_usage": usage}},
            {"type": "event_msg", "payload": {"type": "task_complete", "turn_id": "turn", "last_agent_message": json.dumps(response)}},
        ]
        evidence = {"version": "codex-0.174.0-rollout-observed-v1",
                    "interpretation": "observed lower bound; not a final bill or a hard limit",
                    "threads": [{"thread_id": thread_id, "parent_thread_id": None, "turn_tokens": {"turn": 12},
                                 "total_tokens": 12, "response_count": 1}], "total_tokens": 12,
                    "response_ids_sha256": hashlib.sha256(b'["response"]').hexdigest()}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "session.jsonl"
            path.write_text("\n".join(json.dumps(event) for event in events) + "\n", encoding="utf-8")
            self.assertEqual(len(_verify_log(path, thread_id, prompt, response, evidence)), 64)
            with self.assertRaisesRegex(ValueError, "request or response"):
                _verify_log(path, thread_id, prompt, dict(response, decision="reject"), evidence)
            with self.assertRaisesRegex(ValueError, "request or response"):
                _verify_log(path, thread_id, prompt + "changed", response, evidence)
            with self.assertRaisesRegex(ValueError, "token evidence"):
                _verify_log(path, thread_id, prompt, response, dict(evidence, total_tokens=1))

    def test_invalid_thread_identifier_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "invalid review thread ID"):
            _log_path("../*")

    def test_candidate_files_are_rechecked_before_review(self):
        x = pd.DataFrame({"feature_a": np.arange(40)})
        model = lightgbm.train({"objective": "regression", "verbosity": -1, "num_threads": 1},
                               lightgbm.Dataset(x, label=np.arange(40)), num_boost_round=2)
        runtime = {"python": f"{sys.version_info.major}.{sys.version_info.minor}", "lightgbm": lightgbm.__version__,
                   "cloudpickle": cloudpickle.__version__, "package_sha256": hashlib.sha256(Path(package.__file__).read_bytes()).hexdigest()}
        contents = {"model": model.model_to_string().encode(), "inference_code": Path(predict.__file__).read_bytes(),
                    "features": json.dumps({"features": ["feature_a"], "missing_features": []}).encode(),
                    "dependencies": json.dumps(runtime).encode(),
                    **{name: b'{"mode":"none"}' for name in ("preprocessing", "neutralization", "ensemble")}}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            registry = Registry(root / "registry.sqlite")
            try:
                registry.register_trial("trial", {"synthetic": True})
                HoldoutLedger(registry)
                artifacts = {}
                for name, content in contents.items():
                    path = root / name
                    path.write_bytes(content)
                    registry.register_artifact(name, "trial", name, path, "research")
                    artifacts[name] = name
                candidate = CandidateFiles(registry).register(artifacts)
                self.assertEqual(summarize(registry, candidate)["candidate_id"], candidate)
                real = {"kind": "real-baseline-freeze", "target": "target_jupiter_60", "feature_count": 1,
                        "private_note": "do-not-send"}
                registry.connection.execute("UPDATE trials SET definition = ? WHERE trial_id = ?", (json.dumps(real), "trial"))
                summary = summarize(registry, candidate)
                self.assertEqual(summary["trial_metadata_status"], "declared, not independently verified")
                self.assertNotIn("do-not-send", json.dumps(summary))
                self.assertIn("real baseline", request(summary))
                self.assertEqual(summary["holdout_independence"], "unknown")
                real["feature_count"] = 2
                registry.connection.execute("UPDATE trials SET definition = ? WHERE trial_id = ?", (json.dumps(real), "trial"))
                with self.assertRaisesRegex(ValueError, "feature count"):
                    summarize(registry, candidate)
                real["feature_count"] = 1
                real["kind"] = "unsupported"
                registry.connection.execute("UPDATE trials SET definition = ? WHERE trial_id = ?", (json.dumps(real), "trial"))
                with self.assertRaisesRegex(ValueError, "trial kind"):
                    summarize(registry, candidate)
                real["kind"] = "real-baseline-freeze"
                registry.connection.execute("UPDATE trials SET definition = ? WHERE trial_id = ?", (json.dumps(real), "trial"))
                (root / "model").write_bytes(b"changed")
                with self.assertRaisesRegex(ValueError, "component hash mismatch"):
                    summarize(registry, candidate)
            finally:
                registry.close()


if __name__ == "__main__":
    unittest.main()
