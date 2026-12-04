import hashlib
import unittest

from orchestrator.real_candidate_package_probe import _validate_package_report


class RealPackageValidationTests(unittest.TestCase):
    def test_package_report_must_match_model_features_and_runtime(self):
        payload, model = b"package", b"model"
        features = {"features": ["feature_a"], "missing_features": []}
        runtime = {"python": "3.13", "lightgbm": "4.5.0", "cloudpickle": "3.1.2"}
        report = {"candidate_id": "candidate", "package_sha256": hashlib.sha256(payload).hexdigest(),
                  "model_sha256": hashlib.sha256(model).hexdigest(), **features, "runtime": runtime}
        _validate_package_report(report, "candidate", payload, model, features, runtime)
        for changed in (dict(report, model_sha256="0" * 64), dict(report, missing_features=["feature_a"]),
                        dict(report, runtime=dict(runtime, python="3.10")), dict(report, candidate_id="other")):
            with self.assertRaisesRegex(ValueError, "report mismatch"):
                _validate_package_report(changed, "candidate", payload, model, features, runtime)


if __name__ == "__main__":
    unittest.main()
