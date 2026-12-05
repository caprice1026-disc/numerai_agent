"""固定成果物から Holdout 指標を計算するローカル試作。隔離境界ではない。"""

import hashlib
from importlib.metadata import version
from io import BytesIO
import json
from pathlib import Path
import sys

import lightgbm as lgb
import pandas as pd

from deployment.predict import make_predict
from evaluation import scorer
from evaluation.candidate import CandidateFiles, inference_spec
from evaluation.holdout import HoldoutLedger, exposure_history_verified
from evaluation.holdout_release import normalize_label_release, require_label_release
from registry.store import _json, _now


def _digest(content):
    return hashlib.sha256(content).hexdigest()


def _runtime():
    return {"python": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
            "lightgbm": lgb.__version__, "pandas": pd.__version__, "numpy": version("numpy"),
            "scipy": version("scipy"), "pyarrow": version("pyarrow"), "numerai_tools": version("numerai-tools")}


class HoldoutScoring:
    def __init__(self, registry):
        self.registry = registry
        self.connection = registry.connection
        self.candidates = CandidateFiles(registry)
        self.connection.executescript("""
            CREATE TABLE IF NOT EXISTS holdout_scoring_inputs (
                cohort_id TEXT PRIMARY KEY REFERENCES holdout_cohorts(cohort_id),
                definition TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS holdout_scoring_proofs (
                query_id TEXT PRIMARY KEY REFERENCES holdout_queries(query_id),
                proof TEXT NOT NULL, sha256 TEXT NOT NULL, created_at TEXT NOT NULL
            );
        """)

    def _artifact(self, artifact_id, kind, visibility):
        item = self.registry.get_artifact(artifact_id)
        if item["kind"] != kind or item["visibility"] != visibility:
            raise ValueError("holdout artifact has an invalid kind or visibility")
        try:
            content = Path(item["path"]).read_bytes()
        except OSError as exc:
            raise ValueError("holdout artifact is unavailable") from exc
        if len(content) != item["size_bytes"] or _digest(content) != item["sha256"]:
            raise ValueError("holdout artifact hash mismatch")
        return item["sha256"], content

    def configure(self, cohort_id, dataset_artifact_id, baseline_artifact_id, *, label_release):
        """最初の照会予約より前にデータと基準モデルを固定する。"""
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            row = self.connection.execute("SELECT definition FROM holdout_cohorts WHERE cohort_id = ?", (cohort_id,)).fetchone()
            if row is None:
                raise ValueError("unknown cohort")
            cohort = json.loads(row[0])
            release = normalize_label_release(cohort, label_release)
            dataset = self.registry.get_artifact(dataset_artifact_id)
            if dataset["kind"] != "holdout_dataset" or dataset["visibility"] != "protected":
                raise ValueError("holdout artifact has an invalid kind or visibility")
            if dataset["sha256"] != cohort["dataset_sha256"]:
                raise ValueError("holdout dataset does not match cohort")
            baseline_hash, _ = self._artifact(baseline_artifact_id, "baseline_model", "research")
            definition = {"dataset_id": dataset_artifact_id, "dataset_sha256": dataset["sha256"], "label_release": release,
                          "baseline_id": baseline_artifact_id, "baseline_sha256": baseline_hash,
                          "scorer_sha256": _digest(Path(scorer.__file__).read_bytes()),
                          "runner_sha256": _digest(Path(__file__).read_bytes()), "runtime": _runtime()}
            encoded = _json(definition)
            existing = self.connection.execute("SELECT definition FROM holdout_scoring_inputs WHERE cohort_id = ?", (cohort_id,)).fetchone()
            if existing is not None:
                if existing[0] != encoded:
                    raise ValueError("holdout scoring inputs already fixed")
            else:
                if self.connection.execute("SELECT 1 FROM holdout_queries WHERE cohort_id = ?", (cohort_id,)).fetchone():
                    raise ValueError("holdout scoring inputs must be fixed before any query")
                self.connection.execute("INSERT INTO holdout_scoring_inputs VALUES (?, ?, ?)", (cohort_id, encoded, _now()))
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise

    def _inputs(self, cohort_id):
        owns_snapshot = not self.connection.in_transaction
        if owns_snapshot:
            self.connection.execute("BEGIN")
        try:
            row = self.connection.execute(
                "SELECT c.definition, i.exposure_id, s.definition FROM holdout_cohorts c "
                "LEFT JOIN holdout_invalidated i ON i.cohort_id = c.cohort_id "
                "LEFT JOIN holdout_scoring_inputs s ON s.cohort_id = c.cohort_id WHERE c.cohort_id = ?", (cohort_id,)
            ).fetchone()
            if row is None:
                raise ValueError("unknown cohort")
            if row[1] is not None:
                raise ValueError("cohort is invalidated by known exposure")
            cohort = json.loads(row[0])
            if not exposure_history_verified(self.connection, cohort_id, cohort):
                raise ValueError("cohort exposure history is unverified")
            if row[2] is None:
                raise ValueError("holdout scoring inputs are not fixed")
            inputs = json.loads(row[2])
            require_label_release(cohort, inputs.get("label_release") if isinstance(inputs, dict) else None)
        finally:
            if owns_snapshot:
                self.connection.execute("ROLLBACK")
        if (inputs.get("scorer_sha256") != _digest(Path(scorer.__file__).read_bytes())
                or inputs.get("runner_sha256") != _digest(Path(__file__).read_bytes())
                or inputs.get("runtime") != _runtime()):
            raise ValueError("holdout scoring code or runtime changed")
        dataset_hash, dataset = self._artifact(inputs["dataset_id"], "holdout_dataset", "protected")
        baseline_hash, baseline = self._artifact(inputs["baseline_id"], "baseline_model", "research")
        if (dataset_hash, baseline_hash) != (inputs["dataset_sha256"], inputs["baseline_sha256"]):
            raise ValueError("holdout scoring input binding mismatch")
        return inputs, dataset, baseline

    def score_and_finish(self, query_id, policy, review):
        row = self.connection.execute("SELECT cohort_id, candidate_id, state FROM holdout_queries WHERE query_id = ?", (query_id,)).fetchone()
        if row is None or row[2] not in ("running", "completed"):
            raise ValueError("holdout query is not running or completed")
        cohort_id, candidate_id, _ = row
        cohort = json.loads(self.connection.execute("SELECT definition FROM holdout_cohorts WHERE cohort_id = ?", (cohort_id,)).fetchone()[0])
        inputs, dataset_bytes, baseline_bytes = self._inputs(cohort_id)
        if inputs["dataset_sha256"] != cohort["dataset_sha256"]:
            raise ValueError("holdout dataset does not match cohort")
        contents = self.candidates.read(candidate_id)
        features, _ = inference_spec(contents)
        try:
            data = pd.read_parquet(BytesIO(dataset_bytes))
            candidate_model = lgb.Booster(model_str=contents["model"].decode("utf-8"))
            baseline_model = lgb.Booster(model_str=baseline_bytes.decode("utf-8"))
        except (ValueError, UnicodeError, lgb.basic.LightGBMError) as exc:
            raise ValueError("invalid holdout data or model") from exc
        keys = ["date", "numerai_ticker"]
        target = cohort["target"]
        if not data.columns.is_unique or not set(keys + [target]).issubset(data.columns):
            raise ValueError("holdout dataset is missing keys or target")
        if not isinstance(features["features"], list) or not set(features["features"]).issubset(data.columns):
            raise ValueError("holdout dataset is missing features")
        live = data.set_index(keys)[features["features"]]
        predictions = []
        for model in (candidate_model, baseline_model):
            predict = make_predict(model, features["features"], features["missing_features"])
            predictions.append(predict(live, None).reset_index())
        targets = data[keys + [target]].rename(columns={target: "target"})
        metrics = scorer.score(targets, predictions[0], predictions[1], policy["scorer_version"])
        decision = HoldoutLedger(self.registry).finish(query_id, policy, review, metrics)
        receipt = self.connection.execute("SELECT sha256 FROM holdout_receipts WHERE query_id = ?", (query_id,)).fetchone()[0]
        proof = {"query_id": query_id, "candidate_id": candidate_id, "cohort_id": cohort_id, "inputs": inputs,
                 "receipt_sha256": receipt, "scorer_sha256": _digest(Path(scorer.__file__).read_bytes()),
                 "runner_sha256": _digest(Path(__file__).read_bytes())}
        encoded = _json(proof)
        digest = _digest(encoded.encode("utf-8"))
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            existing = self.connection.execute("SELECT proof, sha256 FROM holdout_scoring_proofs WHERE query_id = ?", (query_id,)).fetchone()
            if existing is not None and existing != (encoded, digest):
                raise ValueError("holdout scoring proof already differs")
            self.connection.execute("INSERT OR IGNORE INTO holdout_scoring_proofs VALUES (?, ?, ?, ?)",
                                    (query_id, encoded, digest, _now()))
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise
        return decision

    def verify(self, query_id, candidate_id):
        row = self.connection.execute("SELECT proof, sha256 FROM holdout_scoring_proofs WHERE query_id = ?", (query_id,)).fetchone()
        if row is None or _digest(row[0].encode("utf-8")) != row[1]:
            raise ValueError("holdout scoring proof is missing or inconsistent")
        proof = json.loads(row[0])
        query = self.connection.execute("SELECT cohort_id, candidate_id, receipt_sha256 FROM holdout_queries WHERE query_id = ?", (query_id,)).fetchone()
        if (query is None or proof.get("query_id") != query_id or proof.get("candidate_id") != candidate_id
                or query[1] != candidate_id or proof.get("cohort_id") != query[0] or proof.get("receipt_sha256") != query[2]):
            raise ValueError("holdout scoring proof does not match query")
        inputs, _, _ = self._inputs(query[0])
        if (proof.get("inputs") != inputs or proof.get("scorer_sha256") != _digest(Path(scorer.__file__).read_bytes())
                or proof.get("runner_sha256") != _digest(Path(__file__).read_bytes())):
            raise ValueError("holdout scoring proof does not match fixed inputs or code")
        self.candidates.read(candidate_id)
