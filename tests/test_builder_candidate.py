import unittest

from orchestrator.builder_candidate import validate_candidate


class BuilderCandidateTests(unittest.TestCase):
    def test_only_literal_whitelisted_parameter_is_accepted(self):
        self.assertEqual(validate_candidate(b'def model_parameters():\n    return {"num_leaves": 7}\n'), {"num_leaves": 7})
        invalid = (b'import os\ndef model_parameters(): return {"num_leaves":7}',
                   b'@print(1)\ndef model_parameters(): return {"num_leaves":7}',
                   b'def model_parameters(): return {"num_leaves": __import__("os")}',
                   b'def model_parameters(): return {"num_leaves": True}',
                   b'def model_parameters(): return {"num_leaves": 8}',
                   b'def model_parameters(): return {"num_leaves": 7, "seed": 1}',
                   b'def model_parameters(x): return {"num_leaves": 7}')
        for source in invalid:
            with self.subTest(source=source), self.assertRaises(ValueError):
                validate_candidate(source)


if __name__ == "__main__":
    unittest.main()
