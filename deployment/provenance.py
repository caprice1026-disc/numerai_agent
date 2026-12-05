"""検証済み候補から固定された予測関数を生成する。"""

import hashlib
import json

from deployment import package
from deployment.ledger import DeploymentLedger
from evaluation.candidate import CandidateFiles, inference_spec
from evaluation.holdout_review import verify_review
from evaluation.holdout_replay import verify_metrics
from evaluation.isolated_holdout import IsolatedHoldoutScoring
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
        self.connection.execute("""CREATE TABLE IF NOT EXISTS candidate_package_probes (
            candidate_id TEXT NOT NULL, sha256 TEXT NOT NULL, probe_directory TEXT NOT NULL,
            spec_sha256 TEXT NOT NULL, created_at TEXT NOT NULL,
            PRIMARY KEY(candidate_id, sha256),
            FOREIGN KEY(candidate_id, sha256) REFERENCES candidate_packages(candidate_id, sha256)
        )""")
        self.connection.execute("""CREATE TABLE IF NOT EXISTS candidate_package_origins (
            candidate_id TEXT NOT NULL, sha256 TEXT NOT NULL, origin TEXT NOT NULL CHECK(origin IN ('local', 'probe')),
            PRIMARY KEY(candidate_id, sha256),
            FOREIGN KEY(candidate_id, sha256) REFERENCES candidate_packages(candidate_id, sha256)
        )""")

    def build(self, candidate_id, output_path, artifact_id, trial_id, registry):
        if registry.connection is not self.connection:
            raise ValueError("registry connection must match")
        contents = self.candidates.read(candidate_id)
        features, versions = inference_spec(contents)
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
            key = (candidate_id, result["package_sha256"])
            origin = self.connection.execute("SELECT origin FROM candidate_package_origins WHERE candidate_id = ? AND sha256 = ?", key).fetchone()
            if origin is not None and origin != ("local",):
                raise ValueError("package already has a different origin")
            self.connection.execute("INSERT OR IGNORE INTO candidate_package_origins VALUES (?, ?, 'local')", key)
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise
        return result

    def verify(self, candidate_id, package_sha256, registry):
        if registry.connection is not self.connection:
            raise ValueError("registry connection must match")
        contents = self.candidates.read(candidate_id)
        row = self.connection.execute("SELECT artifact_id FROM candidate_packages WHERE candidate_id = ? AND sha256 = ?",
                                      (candidate_id, package_sha256)).fetchone()
        if row is None:
            raise ValueError("package is not bound to candidate")
        artifact = registry.get_artifact(row[0])
        if (artifact["kind"] != "submission_package" or artifact["visibility"] != "research"
                or artifact["sha256"] != package_sha256 or not registry.verify_artifact(row[0])):
            raise ValueError("package artifact hash mismatch")
        key = (candidate_id, package_sha256)
        origin = self.connection.execute("SELECT origin FROM candidate_package_origins WHERE candidate_id = ? AND sha256 = ?", key).fetchone()
        probe = self.connection.execute("SELECT probe_directory, spec_sha256 FROM candidate_package_probes "
                                        "WHERE candidate_id = ? AND sha256 = ?", key).fetchone()
        if origin == ("probe",) and probe is not None:
            from deployment.probe_binding import inspect_probe
            evidence = inspect_probe(candidate_id, contents, probe[0])
            if evidence["package_sha256"] != package_sha256 or evidence["spec_sha256"] != probe[1]:
                raise ValueError("package probe evidence differs from binding")
        elif origin != ("local",) or probe is not None:
            raise ValueError("package origin evidence is missing or inconsistent")


class VerifiedDeploymentLedger(DeploymentLedger):
    """ファイルの来歴を照合する提出状態台帳。実送信は行わない。"""

    def __init__(self, registry, *, review_public_key=None, review_evidence=None, review_signature=None):
        super().__init__(registry)
        self.registry = registry
        self.packages = CandidatePackages(registry)
        self.scoring = IsolatedHoldoutScoring(registry)
        self._review = (review_evidence, review_public_key, review_signature)

    def _check_holdout(self, candidate_id, query_id):
        super()._check_holdout(candidate_id, query_id)
        self.scoring.verify(query_id, candidate_id)
        self._check_review(candidate_id, query_id)

    def _check_review(self, candidate_id, query_id):
        if any(item is None for item in self._review):
            raise ValueError("independent review evidence is not verified")
        review = verify_review(self.connection, query_id, *self._review)
        receipt, = self.connection.execute("SELECT receipt_json FROM holdout_receipts WHERE query_id = ?", (query_id,)).fetchone()
        if review["candidate_id"] != candidate_id or json.loads(receipt)["review"] != review:
            raise ValueError("signed independent review differs from the holdout receipt")
        verify_metrics(self.scoring, query_id)

    def _check_package(self, candidate_id, package_sha256):
        self.packages.verify(candidate_id, package_sha256, self.registry)
