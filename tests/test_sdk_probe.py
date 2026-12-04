import unittest

from orchestrator.sdk_probe import validate_result


class ProbeResultTests(unittest.TestCase):
    def test_accepts_expected_result(self):
        validate_result("completed", '{"result":5}')

    def test_rejects_incorrect_results_and_status(self):
        for status, result in (("failed", '{"result":5}'), ("completed", None),
                               ("completed", '{"result":true}'), ("completed", '{"result":6}'),
                               ("completed", '{"result":5,"extra":1}')):
            with self.subTest(status=status, result=result), self.assertRaises(ValueError):
                validate_result(status, result)


if __name__ == "__main__":
    unittest.main()
