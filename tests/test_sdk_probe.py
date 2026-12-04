import unittest
import threading

from orchestrator.sdk_probe import run_turn, validate_result


class ProbeResultTests(unittest.TestCase):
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
