"""特徴量専用 Docker 推論を Holdout の試作台帳へ接続する。"""

import hashlib
import json
from pathlib import Path
import re

from evaluation import holdout_scoring, scorer
from evaluation.candidate import inference_spec
from evaluation.holdout import HoldoutLedger, _hash, exposure_history_verified, policy_hash
from evaluation.holdout_projection import load_features, load_targets, verify_predictions
from evaluation.holdout_review import verify_review
from evaluation.holdout_scoring import HoldoutScoring, _digest
from orchestrator import holdout_inference
from registry.ssh_signatures import validate_ed25519_public_key
from registry.store import _json, _now


ROOT = Path(__file__).resolve().parent.parent


def _code_hashes():
    return {name: _digest((ROOT / name).read_bytes()) for name in (
        "orchestrator/holdout_inference.py", "orchestrator/holdout_inference_worker.py",
        "orchestrator/container_runner.py", "deployment/predict.py", "evaluation/candidate.py",
        "evaluation/holdout.py", "evaluation/holdout_projection.py", "evaluation/holdout_release.py", "evaluation/holdout_replay.py",
        "evaluation/holdout_review.py", "evaluation/isolated_holdout.py",
        "registry/ssh_signatures.py", "registry/store.py")}


class IsolatedHoldoutScoring(HoldoutScoring):
    def __init__(self, registry):
        super().__init__(registry)
        self.connection.execute("""CREATE TABLE IF NOT EXISTS holdout_isolation_config (
            cohort_id TEXT PRIMARY KEY REFERENCES holdout_cohorts(cohort_id),
            definition TEXT NOT NULL, created_at TEXT NOT NULL
        )""")
        self.connection.execute("""CREATE TABLE IF NOT EXISTS holdout_inference_checkpoints (
            query_id TEXT PRIMARY KEY REFERENCES holdout_queries(query_id),
            evidence TEXT NOT NULL, sha256 TEXT NOT NULL, created_at TEXT NOT NULL
        )""")
        self.connection.execute("""CREATE TABLE IF NOT EXISTS holdout_inference_starts (
            query_id TEXT PRIMARY KEY REFERENCES holdout_queries(query_id), created_at TEXT NOT NULL
        )""")
        self.connection.execute("""CREATE TABLE IF NOT EXISTS holdout_score_approvals (
            query_id TEXT PRIMARY KEY REFERENCES holdout_queries(query_id),
            approval TEXT NOT NULL, sha256 TEXT NOT NULL, created_at TEXT NOT NULL
        )""")

    def configure_isolation(self, cohort_id, image_id, *, review_public_key):
        if not isinstance(image_id, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
            raise ValueError("image must be an immutable local image ID")
        validate_ed25519_public_key(review_public_key)
        definition = _json({"image_id": image_id, "code": _code_hashes(), "review_public_key": review_public_key})
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            if self.connection.execute("SELECT 1 FROM holdout_scoring_inputs WHERE cohort_id = ?", (cohort_id,)).fetchone() is None:
                raise ValueError("holdout scoring inputs are not fixed")
            row = self.connection.execute("SELECT definition FROM holdout_isolation_config WHERE cohort_id = ?", (cohort_id,)).fetchone()
            if row is not None:
                if row[0] != definition:
                    raise ValueError("holdout isolation configuration already fixed")
            else:
                if self.connection.execute("SELECT 1 FROM holdout_queries WHERE cohort_id = ?", (cohort_id,)).fetchone():
                    raise ValueError("holdout isolation must be fixed before any query")
                self.connection.execute("INSERT INTO holdout_isolation_config VALUES (?, ?, ?)", (cohort_id, definition, _now()))
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise

    def _isolation(self, cohort_id):
        row = self.connection.execute("SELECT definition FROM holdout_isolation_config WHERE cohort_id = ?", (cohort_id,)).fetchone()
        if row is None:
            raise ValueError("holdout isolation is not fixed")
        config = json.loads(row[0])
        if config.get("code") != _code_hashes():
            raise ValueError("holdout isolation code changed")
        return config

    def score_and_finish(self, query_id, policy, review):
        raise ValueError("use score_and_finish_isolated for this scoring service")

    def _record_approval(self, query_id, evidence, signature):
        if not isinstance(signature, str):
            raise ValueError("independent review signature is required before holdout scoring")
        signature = signature.replace("\r\n", "\n").strip()
        approval = _json({"evidence": evidence, "signature": signature})
        digest = _digest(approval.encode("utf-8"))
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            review = verify_review(self.connection, query_id, json.loads(approval)["evidence"], None, signature)
            stored = self.connection.execute(
                "SELECT approval, sha256 FROM holdout_score_approvals WHERE query_id = ?", (query_id,)
            ).fetchone()
            if stored is None:
                state = self.connection.execute("SELECT state FROM holdout_queries WHERE query_id = ?", (query_id,)).fetchone()
                started = self.connection.execute("SELECT 1 FROM holdout_inference_starts WHERE query_id = ?", (query_id,)).fetchone()
                checkpoint = self.connection.execute("SELECT 1 FROM holdout_inference_checkpoints WHERE query_id = ?", (query_id,)).fetchone()
                attempt = self.connection.execute(
                    "SELECT 1 FROM attempts WHERE attempt_id = ?", ("holdout-inference:" + query_id,)
                ).fetchone()
                if state != ("running",) or started is not None or checkpoint is not None or attempt is not None:
                    raise ValueError("holdout query has no review recorded before inference")
                self.connection.execute("INSERT INTO holdout_score_approvals VALUES (?, ?, ?, ?)",
                                        (query_id, approval, digest, _now()))
            elif stored != (approval, digest):
                raise ValueError("holdout query already has a different review approval")
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise
        return review

    def _verify_completed_approval(self, query_id):
        row = self.connection.execute(
            "SELECT a.approval, a.sha256, r.receipt_json, r.sha256, q.receipt_sha256 FROM holdout_queries q "
            "JOIN holdout_score_approvals a ON a.query_id = q.query_id "
            "JOIN holdout_receipts r ON r.query_id = q.query_id WHERE q.query_id = ? AND q.state = 'completed'",
            (query_id,),
        ).fetchone()
        if (row is None or _digest(row[0].encode("utf-8")) != row[1]
                or _digest(row[2].encode("utf-8")) != row[3] or row[3] != row[4]):
            raise ValueError("stored holdout review approval or receipt is missing or inconsistent")
        approval = json.loads(row[0])
        if not isinstance(approval, dict) or set(approval) != {"evidence", "signature"}:
            raise ValueError("stored holdout review approval is invalid")
        review = verify_review(self.connection, query_id, approval["evidence"], None, approval["signature"])
        if json.loads(row[2]).get("review") != review:
            raise ValueError("stored holdout review approval differs from the receipt")

    def score_and_finish_isolated(self, query_id, policy, review_evidence, directory, *, signature=None):
        row = self.connection.execute(
            "SELECT q.cohort_id, q.candidate_id, q.state, q.decision, c.definition FROM holdout_queries q "
            "JOIN holdout_cohorts c ON c.cohort_id = q.cohort_id WHERE q.query_id = ?", (query_id,),
        ).fetchone()
        if row is None or row[2] not in ("running", "completed"):
            raise ValueError("holdout query is not running or completed")
        cohort_id, candidate_id, state, decision, definition = row
        cohort = json.loads(definition)
        if policy_hash(policy) != cohort["policy_sha256"]:
            raise ValueError("promotion policy does not match the frozen cohort")
        config = self._isolation(cohort_id)
        review = self._record_approval(query_id, review_evidence, signature)
        existing = self.connection.execute("SELECT 1 FROM holdout_scoring_proofs WHERE query_id = ?", (query_id,)).fetchone()
        if existing:
            if state != "completed" or decision not in ("pass", "fail"):
                raise ValueError("scoring proof does not match query state")
            self.verify(query_id, candidate_id)
            receipt = HoldoutLedger(self.registry).get_protected_receipt(query_id)
            if receipt["policy"] != policy or receipt["review"] != review:
                raise ValueError("completed query has a different policy or review")
            return decision
        inputs, dataset_bytes, baseline = self._inputs(cohort_id)
        if inputs["dataset_sha256"] != cohort["dataset_sha256"]:
            raise ValueError("holdout dataset does not match cohort")
        contents = self.candidates.read(candidate_id)
        features, runtime = inference_spec(contents, check_runtime=False)
        parquet, data, keys = load_features(dataset_bytes, features["features"], cohort)
        trial_id = self.registry.get_artifact(inputs["dataset_id"])["trial_id"]
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            if self.connection.execute("SELECT 1 FROM holdout_invalidated WHERE cohort_id = ?", (cohort_id,)).fetchone():
                raise ValueError("cohort is invalidated by known exposure")
            if not exposure_history_verified(self.connection, cohort_id, cohort):
                raise ValueError("cohort exposure history is unverified")
            checkpoint = self.connection.execute("SELECT evidence, sha256 FROM holdout_inference_checkpoints WHERE query_id = ?", (query_id,)).fetchone()
            prior_attempt = self.connection.execute("SELECT status FROM attempts WHERE attempt_id = ?", ("holdout-inference:" + query_id,)).fetchone()
            if checkpoint is not None:
                if (_digest(checkpoint[0].encode("utf-8")) != checkpoint[1] or prior_attempt != ("succeeded",)):
                    raise ValueError("inference checkpoint is inconsistent")
            else:
                prior_start = self.connection.execute("SELECT 1 FROM holdout_inference_starts WHERE query_id = ?", (query_id,)).fetchone()
                current = self.connection.execute("SELECT state, candidate_id FROM holdout_queries WHERE query_id = ?", (query_id,)).fetchone()
                if current != ("running", candidate_id) or prior_attempt is not None or prior_start is not None:
                    raise ValueError("inference has no checkpoint; manual reconciliation required")
                self.connection.execute("INSERT INTO holdout_inference_starts VALUES (?, ?)", (query_id, _now()))
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise
        predictions, evidence = holdout_inference.run(self.registry, trial_id, query_id, config["image_id"], directory,
                                                       data, contents["model"], baseline, features["features"],
                                                       features["missing_features"], runtime)
        verify_predictions(predictions, keys)
        evidence_json = _json(evidence)
        evidence_sha256 = _digest(evidence_json.encode("utf-8"))
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            if self.connection.execute("SELECT 1 FROM holdout_invalidated WHERE cohort_id = ?", (cohort_id,)).fetchone():
                raise ValueError("cohort is invalidated by known exposure")
            if not exposure_history_verified(self.connection, cohort_id, cohort):
                raise ValueError("cohort exposure history is unverified")
            existing_checkpoint = self.connection.execute("SELECT evidence, sha256 FROM holdout_inference_checkpoints WHERE query_id = ?", (query_id,)).fetchone()
            if existing_checkpoint is not None and existing_checkpoint != (evidence_json, evidence_sha256):
                raise ValueError("inference checkpoint differs from existing output")
            if existing_checkpoint is None:
                current = self.connection.execute("SELECT state, candidate_id FROM holdout_queries WHERE query_id = ?", (query_id,)).fetchone()
                if current != ("running", candidate_id):
                    raise ValueError("query changed before inference checkpoint")
                self.connection.execute("INSERT INTO holdout_inference_checkpoints VALUES (?, ?, ?, ?)",
                                        (query_id, evidence_json, evidence_sha256, _now()))
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise
        targets = load_targets(parquet, cohort["target"])
        candidate = predictions[scorer.KEYS + ["candidate"]].rename(columns={"candidate": "prediction"})
        baseline_predictions = predictions[scorer.KEYS + ["baseline"]].rename(columns={"baseline": "prediction"})
        metrics = scorer.score(targets, candidate, baseline_predictions, policy["scorer_version"])
        result = HoldoutLedger(self.registry).finish(query_id, policy, review, metrics)
        artifact_id = "holdout-predictions:" + query_id
        self.registry.register_artifact(artifact_id, trial_id, "holdout_predictions",
                                        Path(directory).absolute() / "output/predictions.parquet", "protected")
        artifact = self.registry.get_artifact(artifact_id)
        if artifact["sha256"] != evidence["predictions_sha256"] or not self.registry.verify_artifact(artifact_id):
            raise ValueError("isolated predictions hash mismatch")
        receipt_hash = self.connection.execute("SELECT sha256 FROM holdout_receipts WHERE query_id = ?", (query_id,)).fetchone()[0]
        proof = {"query_id": query_id, "candidate_id": candidate_id, "cohort_id": cohort_id, "inputs": inputs,
                 "receipt_sha256": receipt_hash, "scorer_sha256": _digest(Path(scorer.__file__).read_bytes()),
                 "runner_sha256": _digest(Path(holdout_scoring.__file__).read_bytes()),
                 "isolation": config, "evidence": evidence, "predictions_artifact_id": artifact_id}
        encoded = _json(proof)
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            digest = hashlib.sha256(encoded.encode()).hexdigest()
            existing_proof = self.connection.execute("SELECT proof, sha256 FROM holdout_scoring_proofs WHERE query_id = ?", (query_id,)).fetchone()
            if existing_proof is not None and existing_proof != (encoded, digest):
                raise ValueError("holdout scoring proof already differs")
            self.connection.execute("INSERT OR IGNORE INTO holdout_scoring_proofs VALUES (?, ?, ?, ?)",
                                    (query_id, encoded, digest, _now()))
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise
        return result

    def verify(self, query_id, candidate_id):
        self._verify_completed_approval(query_id)
        super().verify(query_id, candidate_id)
        proof = json.loads(self.connection.execute("SELECT proof FROM holdout_scoring_proofs WHERE query_id = ?", (query_id,)).fetchone()[0])
        query = self.connection.execute("SELECT state, decision FROM holdout_queries WHERE query_id = ?", (query_id,)).fetchone()
        if query is None or query[0] != "completed" or query[1] not in ("pass", "fail"):
            raise ValueError("scoring proof does not match query state")
        config = self._isolation(proof["cohort_id"])
        evidence = proof.get("evidence")
        if proof.get("isolation") != config or not isinstance(evidence, dict):
            raise ValueError("isolated holdout evidence is missing or inconsistent")
        checkpoint = self.connection.execute("SELECT evidence, sha256 FROM holdout_inference_checkpoints WHERE query_id = ?", (query_id,)).fetchone()
        if (checkpoint is None or _digest(checkpoint[0].encode("utf-8")) != checkpoint[1]
                or json.loads(checkpoint[0]) != evidence):
            raise ValueError("inference checkpoint is missing or inconsistent")
        artifact = self.registry.get_artifact(proof.get("predictions_artifact_id"))
        if (artifact["kind"] != "holdout_predictions" or artifact["visibility"] != "protected"
                or artifact["sha256"] != evidence.get("predictions_sha256")
                or not self.registry.verify_artifact(proof["predictions_artifact_id"])):
            raise ValueError("isolated predictions are missing or inconsistent")
        attempt = self.registry.get_attempt(evidence.get("attempt_id"))
        if (attempt["status"] != "succeeded" or attempt["result"] != evidence.get("runner")
                or attempt["external_job_id"] != evidence.get("job_name")):
            raise ValueError("isolated inference attempt is inconsistent")
        hashes = evidence.get("input_sha256")
        contents = self.candidates.read(candidate_id)
        features, runtime = inference_spec(contents, check_runtime=False)
        _, dataset, _ = self._inputs(proof["cohort_id"])
        cohort = json.loads(self.connection.execute("SELECT definition FROM holdout_cohorts WHERE cohort_id = ?",
                                                    (proof["cohort_id"],)).fetchone()[0])
        _, data, _ = load_features(dataset, features["features"], cohort)
        feature_bytes = holdout_inference.feature_parquet(data, features["features"])
        settings = json.dumps({"features": features["features"], "missing_features": features["missing_features"],
                               "runtime": runtime}, sort_keys=True, separators=(",", ":")).encode()
        if (not isinstance(hashes, dict) or hashes.get("candidate.txt") != _digest(contents["model"])
                or hashes.get("baseline.txt") != proof["inputs"]["baseline_sha256"]
                or hashes.get("predict.py") != config["code"]["deployment/predict.py"]
                or hashes.get("worker.py") != config["code"]["orchestrator/holdout_inference_worker.py"]
                or hashes.get("features.parquet") != _digest(feature_bytes)
                or hashes.get("settings.json") != _digest(settings)):
            raise ValueError("isolated inference input bindings are inconsistent")
        receipt = self.connection.execute("SELECT receipt_json, sha256 FROM holdout_receipts WHERE query_id = ?", (query_id,)).fetchone()
        if receipt is None or _digest(receipt[0].encode("utf-8")) != receipt[1] or receipt[1] != proof["receipt_sha256"]:
            raise ValueError("holdout receipt is missing or inconsistent")
