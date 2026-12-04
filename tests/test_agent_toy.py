from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from orchestrator.agent_toy import PLAN_SCHEMA, TRIAL, _comparison, _response, _roles, _stage
from registry.store import Registry


class AgentToyTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.registry = Registry(Path(self.directory.name) / "registry.sqlite")
        self.addCleanup(self.registry.close)
        self.registry.register_trial(TRIAL, {"synthetic": True})

    def test_stage_records_result_and_never_repeats_completed_or_uncertain_request(self):
        codex = SimpleNamespace(thread_start=lambda **kwargs: SimpleNamespace(id="parent"))
        result = SimpleNamespace(status=SimpleNamespace(value="completed"),
                                 final_response='{"transform":"invert","hypothesis":"test"}', items=[], usage=None)
        with patch("orchestrator.agent_toy.verify_mcp_scope", return_value=[]), \
                patch("orchestrator.agent_toy._roles", return_value={}), \
                patch("orchestrator.agent_toy.run_turn", return_value=result) as turn:
            first = _stage(self.registry, codex, "cwd", "plan", "task", PLAN_SCHEMA, {"researcher"})
            self.assertEqual(first["response"]["transform"], "invert")
            self.assertEqual(first, _stage(self.registry, codex, "cwd", "plan", "task", PLAN_SCHEMA, {"researcher"}))
            self.assertEqual(turn.call_count, 1)
            with self.assertRaisesRegex(ValueError, "request differs"):
                _stage(self.registry, codex, "cwd", "plan", "different task", PLAN_SCHEMA, {"researcher"})
        self.registry.reserve_attempt("analysis", "analysis", TRIAL, "analysis", "analysis:parent")
        self.registry.start_attempt("analysis", "analysis:parent")
        with self.assertRaisesRegex(RuntimeError, "unresolved"):
            _stage(self.registry, codex, "cwd", "analysis", "task", PLAN_SCHEMA, set())

    def test_rejects_wrong_roles_and_unsupported_output(self):
        item = lambda kind, role, thread: {"type": "subAgentActivity", "kind": kind,
                                           "agentPath": "/" + role, "agentThreadId": thread}
        events = [item("started", "researcher", "one"), item("started", "researcher", "two"),
                  item("completed", "researcher", "one"), item("completed", "researcher", "two")]
        with self.assertRaisesRegex(ValueError, "roles"):
            _roles(None, "parent", events, {"researcher", "builder"})
        result = SimpleNamespace(status=SimpleNamespace(value="completed"),
                                 final_response='{"transform":"other","hypothesis":"test"}')
        with self.assertRaisesRegex(ValueError, "unsupported"):
            _response(result, PLAN_SCHEMA)
        self.assertEqual(_comparison({"mean_difference": -0.1}), "worse")
        self.assertEqual(_comparison({"mean_difference": 0}), "equal")
        self.assertEqual(_comparison({"mean_difference": 0.1}), "better")


if __name__ == "__main__":
    unittest.main()
