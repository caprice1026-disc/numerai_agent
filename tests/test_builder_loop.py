from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from orchestrator.builder_loop import PLAN_SCHEMA, TRIAL, _sdk_stage
from registry.store import Registry


class BuilderLoopTests(unittest.TestCase):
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
                    first = _sdk_stage(registry, None, thread, "test", "prompt", PLAN_SCHEMA, {"builder"})
                    self.assertEqual(first, _sdk_stage(registry, None, thread, "test", "prompt", PLAN_SCHEMA, {"builder"}))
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
