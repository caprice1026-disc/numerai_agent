import unittest

from deployment.numerai import read_model_state


class API:
    def __init__(self, response, round_number=1413):
        self.response = response
        self.round_number = round_number

    def raw_query(self, query, variables, authorization):
        assert authorization and variables == {"model": "model-1"}
        return self.response

    def get_current_round(self):
        return self.round_number


class NumeraiTests(unittest.TestCase):
    def test_preserves_remote_states_without_inventing_success(self):
        data = {"computePickles": [{"id": "upload-1", "validationStatus": "UNKNOWN"}],
                "submissions": [{"id": "submission-1", "selected": False, "round": {"number": 1413}}]}
        result = read_model_state(API({"data": data}), "model-1")
        self.assertEqual(result["uploads"][0]["validationStatus"], "UNKNOWN")
        self.assertFalse(result["submissions"][0]["selected"])
        self.assertEqual(result["current_round"], 1413)

    def test_rejects_incomplete_or_failed_response(self):
        for response in ({"errors": [{"message": "failure"}]}, {"data": {"computePickles": []}},
                         {"data": {"computePickles": [{}], "submissions": []}}):
            with self.subTest(response=response), self.assertRaises(RuntimeError):
                read_model_state(API(response), "model-1")
        with self.assertRaises(RuntimeError):
            read_model_state(API({"data": {"computePickles": [], "submissions": []}}, None), "model-1")


if __name__ == "__main__":
    unittest.main()
