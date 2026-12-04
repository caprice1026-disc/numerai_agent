"""検証済み候補から固定された予測関数を生成する。"""

import hashlib
import json
from pathlib import Path

from deployment import package, predict
from deployment.ledger import DeploymentLedger
from evaluation.candidate import CandidateFiles
from registry.store import _now


class CandidatePackages:
    def __init__(self, registry):
        self.connection = registry.connection
        self.candidates = CandidateFiles(registry)
        self.connection.execute("""CREATE TABLE IF NOT EXISTS candidate_packages (
            candidate_id TEXT NOT NULL REFERENCES holdout_candidates(candidate_id),
            artifact_id TEXT NOT NULL REFERENCES artifacts(artifact_id),
            sha256 TEXT NOT NULL, created_at TEXT NOT NULL,
            PRIMARY KEY(candidate_id, sha256)
        )""")

    def build(self, candidate_id, output_path, artifact_id, trial_id, registry):
        if registry.connection is not self.connection:
            raise ValueError("registry connection must match")
        contents = self.candidates.read(candidate_id)
        try:
            features = json.loads(contents["features"])
            runtime = json.loads(contents["dependencies"])
            modes = [json.loads(contents[name]) for name in ("preprocessing", "neutralization", "ensemble")]
        except (UnicodeError, ValueError) as exc:
            raise ValueError("candidate settings are invalid JSON") from exc
        if modes != [{"mode": "none"}] * 3:
            raise ValueError("only candidates without additional transforms are supported")
        if not isinstance(features, dict) or set(features) != {"features", "missing_features"}:
            raise ValueError("candidate features are invalid")
        if not isinstance(runtime, dict) or set(runtime) != {"python", "lightgbm", "cloudpickle", "package_sha256"}:
            raise ValueError("candidate dependencies are invalid")
        if contents["inference_code"] != Path(predict.__file__).read_bytes():
            raise ValueError("inference code does not match candidate")
        if runtime["package_sha256"] != hashlib.sha256(Path(package.__file__).read_bytes()).hexdigest():
            raise ValueError("packaging code does not match candidate")
        versions = {name: runtime[name] for name in ("python", "lightgbm", "cloudpickle")}
        result = package._package_bytes(contents["model"], hashlib.sha256(contents["model"]).hexdigest(),
                                        features["features"], features["missing_features"], output_path, versions)
        registry.register_artifact(artifact_id, trial_id, "submission_package", output_path, "research")
        self.candidates.read(candidate_id)
        if (registry.get_artifact(artifact_id)["sha256"] != result["package_sha256"]
                or not registry.verify_artifact(artifact_id)):
            raise ValueError("package artifact hash mismatch")
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            row = self.connection.execute("SELECT artifact_id FROM candidate_packages WHERE candidate_id = ? AND sha256 = ?",
                                          (candidate_id, result["package_sha256"])).fetchone()
            if row is not None and row[0] != artifact_id:
                raise ValueError("package already has a different artifact binding")
            self.connection.execute("INSERT OR IGNORE INTO candidate_packages VALUES (?, ?, ?, ?)",
                                    (candidate_id, artifact_id, result["package_sha256"], _now()))
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise
        return result

    def verify(self, candidate_id, package_sha256, registry):
        if registry.connection is not self.connection:
            raise ValueError("registry connection must match")
        self.candidates.read(candidate_id)
        row = self.connection.execute("SELECT artifact_id FROM candidate_packages WHERE candidate_id = ? AND sha256 = ?",
                                      (candidate_id, package_sha256)).fetchone()
        if row is None:
            raise ValueError("package is not bound to candidate")
        artifact = registry.get_artifact(row[0])
        if (artifact["kind"] != "submission_package" or artifact["visibility"] != "research"
                or artifact["sha256"] != package_sha256 or not registry.verify_artifact(row[0])):
            raise ValueError("package artifact hash mismatch")


class VerifiedDeploymentLedger(DeploymentLedger):
    """ファイルの来歴を照合する提出状態台帳。実送信は行わない。"""

    def __init__(self, registry):
        super().__init__(registry)
        self.registry = registry
        self.packages = CandidatePackages(registry)

    def _check_package(self, candidate_id, package_sha256):
        self.packages.verify(candidate_id, package_sha256, self.registry)
