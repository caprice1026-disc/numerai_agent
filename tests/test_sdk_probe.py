import unittest
import threading
from types import SimpleNamespace

from orchestrator.sdk_probe import run_turn, validate_result, verify_mcp_scope, verify_thread_identity


class ProbeResultTests(unittest.TestCase):
    def test_thread_identity_requires_role_parent_and_fresh_reviewer(self):
        thread = SimpleNamespace(id="child", agent_role="builder", parent_thread_id="parent", forked_from_id=None)
        client = SimpleNamespace(thread_read=lambda thread_id: SimpleNamespace(thread=thread))
        codex = SimpleNamespace(_client=client)
        verify_thread_identity(codex, "child", "builder", "parent")
        for thread_id, role, parent in (("other", "builder", "parent"), ("child", "researcher", "parent"),
                                        ("child", "builder", "other")):
            with self.subTest(thread_id=thread_id, role=role, parent=parent), self.assertRaises(ValueError):
                verify_thread_identity(codex, thread_id, role, parent)
        thread.agent_role = None
        thread.parent_thread_id = None
        thread.forked_from_id = "earlier"
        with self.assertRaises(ValueError):
            verify_thread_identity(codex, "child", None, None)

    def test_mcp_scope_checks_all_pages_and_rejects_active_or_broken_servers(self):
        def server(status="disabled", tools=(), error=None):
            return SimpleNamespace(name="test", runtime_status=SimpleNamespace(value=status),
                                   tools=tools, resources=[], resource_templates=[], tools_error=error)

        class Client:
            def __init__(self, pages):
                self.pages = iter(pages)

            def request(self, method, params, response_model):
                return next(self.pages)

        def check(pages):
            codex = SimpleNamespace(_client=Client(pages))
            return verify_mcp_scope(codex, SimpleNamespace(id="thread"))

        page = lambda servers, cursor=None: SimpleNamespace(data=servers, next_cursor=cursor)
        self.assertEqual(len(check([page([server()], "next"), page([server()])])), 2)
        for bad in (server(status="connected"), server(tools=["tool"]), server(error="failed")):
            with self.subTest(server=bad), self.assertRaises(RuntimeError):
                check([page([server()], "next"), page([bad])])
        with self.assertRaises(RuntimeError):
            check([page([], "same"), page([], "same")])

    def test_accepts_expected_result(self):
        validate_result("completed", '{"result":5}')

    def test_rejects_incorrect_results_and_status(self):
        for status, result in (("failed", '{"result":5}'), ("completed", None),
                               ("completed", '{"result":true}'), ("completed", '{"result":6}'),
                               ("completed", '{"result":5,"extra":1}')):
            with self.subTest(status=status, result=result), self.assertRaises(ValueError):
                validate_result(status, result)

    def test_deadline_requests_interruption(self):
        interrupted = threading.Event()

        class Handle:
            def interrupt(self):
                interrupted.set()

            def run(self):
                self_assertion = interrupted.wait(timeout=2)
                if not self_assertion:
                    raise RuntimeError("interrupt was not requested")
                return object()

        class Thread:
            def turn(self, prompt, output_schema):
                return Handle()

        with self.assertRaises(TimeoutError):
            run_turn(Thread(), "test", timeout_seconds=0.01)
        self.assertTrue(interrupted.is_set())


if __name__ == "__main__":
    unittest.main()
