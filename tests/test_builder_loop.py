from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from orchestrator.budget import Budget
from orchestrator.builder_loop import PLAN_SCHEMA, TRIAL, _next_native_limit, _sdk_stage, run
from registry.store import Registry


class BuilderLoopTests(unittest.TestCase):
    def test_next_native_limit_respects_observed_remaining_capacity(self):
        with tempfile.TemporaryDirectory() as directory:
            registry = Registry(Path(directory) / "registry.sqlite")
            try:
                registry.register_trial(TRIAL, {"synthetic": True})
                registry.transition(TRIAL, "start", "running", {})
                self.assertEqual(_next_native_limit(registry, 0), 100000)
                self.assertEqual(_next_native_limit(registry, 499000), 1000)
                with self.assertRaisesRegex(RuntimeError, "insufficient"):
                    _next_native_limit(registry, 500000)
                self.assertEqual(registry.get_trial(TRIAL)["state"], "failed")
            finally:
                registry.close()

    def test_observed_overrun_stops_before_training(self):
        with tempfile.TemporaryDirectory() as directory:
            def observe(registry, stages):
                budget = Budget(registry)
                digest = budget.observe("builder-budget", {"llm_tokens": 600000}, {"source": "test"})
                return {"observed_tokens": 600000, "evidence_sha256": digest, "remaining": budget.remaining(TRIAL)}
            with patch("orchestrator.builder_loop._build", return_value={"thread_id": "parent"}), \
                    patch("orchestrator.builder_loop.observe_stages", side_effect=observe), \
                    patch("orchestrator.builder_loop._job", side_effect=AssertionError("training must not start")):
                with self.assertRaisesRegex(RuntimeError, "exceeds"):
                    run(directory, "sha256:" + "1" * 64)
            registry = Registry(Path(directory) / "registry.sqlite")
            try:
                self.assertEqual(registry.get_trial(TRIAL)["state"], "failed")
                self.assertEqual(Budget(registry).remaining(TRIAL)["llm_tokens"], -100000)
            finally:
                registry.close()

    def test_sdk_stage_is_idempotent_and_refuses_changed_request(self):
        with tempfile.TemporaryDirectory() as directory:
            registry = Registry(Path(directory) / "registry.sqlite")
            try:
                registry.register_trial(TRIAL, {"synthetic": True})
                thread = SimpleNamespace(id="parent")
                record = {"thread_id": "parent", "response": {"hypothesis": "test", "filename": "candidate.py", "num_leaves": "7"},
                          "roles": {}, "items": [], "parent_usage": None, "child_usage": None}
                with patch("orchestrator.builder_loop.run_turn", return_value=object()) as turn, \
                        patch("orchestrator.builder_loop._sdk_result", return_value=record):
                    first = _sdk_stage(registry, None, thread, "test", "prompt", PLAN_SCHEMA, {"builder"}, native_limit=1000)
                    self.assertEqual(first["native_limit"], 1000)
                    self.assertEqual(first, _sdk_stage(registry, None, thread, "test", "prompt", PLAN_SCHEMA, {"builder"}, native_limit=500))
                    self.assertEqual(turn.call_count, 1)
                    with self.assertRaisesRegex(RuntimeError, "request changed"):
                        _sdk_stage(registry, None, thread, "test", "changed", PLAN_SCHEMA, {"builder"})
                registry.reserve_attempt("unknown", "unknown", TRIAL, "unknown", "unknown:parent")
                registry.start_attempt("unknown", "unknown:parent")
                with self.assertRaisesRegex(RuntimeError, "unresolved"):
                    _sdk_stage(registry, None, thread, "unknown", "prompt", PLAN_SCHEMA, {"builder"})
            finally:
                registry.close()


if __name__ == "__main__":
    unittest.main()
