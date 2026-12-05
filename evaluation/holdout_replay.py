"""既存の隔離推論の予測と固定ラベルから採点記録を再検証する。"""

from io import BytesIO
import json

import pandas as pd

from evaluation import scorer
from evaluation.holdout_release import require_label_release
from evaluation.holdout_scoring import _digest
from registry.store import _json


def _replay_metrics(dataset, predictions, target, scorer_version):
    data = pd.read_parquet(BytesIO(dataset))
    forecast = pd.read_parquet(BytesIO(predictions))
    if not data.columns.is_unique or not set(scorer.KEYS + [target]).issubset(data.columns):
        raise ValueError("holdout replay is missing target or keys")
    if forecast.columns.tolist() != scorer.KEYS + ["candidate", "baseline"]:
        raise ValueError("holdout replay predictions have incorrect columns")
    targets = data[scorer.KEYS + [target]].rename(columns={target: "target"})
    candidate = forecast[scorer.KEYS + ["candidate"]].rename(columns={"candidate": "prediction"})
    baseline = forecast[scorer.KEYS + ["baseline"]].rename(columns={"baseline": "prediction"})
    return scorer.score(targets, candidate, baseline, scorer_version)


def _check_metrics(replayed, recorded):
    if _json(replayed) != _json(recorded):
        raise ValueError("isolated holdout metrics differ from replayed predictions")


def verify_metrics(scoring, query_id):
    """隔離推論の証拠を照合済みの照会について、保存予測から採点を再計算する。"""
    connection = scoring.connection
    owns_snapshot = not connection.in_transaction
    if owns_snapshot:
        connection.execute("BEGIN")
    try:
        row = connection.execute(
            "SELECT c.definition, q.receipt_sha256, r.receipt_json, r.sha256, p.proof, p.sha256, s.definition "
            "FROM holdout_queries q JOIN holdout_cohorts c ON c.cohort_id = q.cohort_id "
            "JOIN holdout_receipts r ON r.query_id = q.query_id "
            "JOIN holdout_scoring_proofs p ON p.query_id = q.query_id "
            "JOIN holdout_scoring_inputs s ON s.cohort_id = c.cohort_id WHERE q.query_id = ? AND q.state = 'completed'",
            (query_id,),
        ).fetchone()
        if row is None:
            raise ValueError("isolated holdout replay requires a completed query and scoring proof")
        cohort_definition, query_receipt_sha, receipt_json, receipt_sha, proof_json, proof_sha, scoring_definition = row
        if (_digest(receipt_json.encode("utf-8")) != receipt_sha or query_receipt_sha != receipt_sha
                or _digest(proof_json.encode("utf-8")) != proof_sha):
            raise ValueError("isolated holdout replay receipt or scoring proof is inconsistent")
        cohort, receipt, proof = map(json.loads, (cohort_definition, receipt_json, proof_json))
        artifact = "holdout-predictions:" + query_id
        if (receipt["query_id"] != query_id or receipt["cohort"] != cohort or proof["query_id"] != query_id
                or proof["receipt_sha256"] != receipt_sha or proof["predictions_artifact_id"] != artifact
                or proof["evidence"]["attempt_id"] != "holdout-inference:" + query_id):
            raise ValueError("isolated holdout replay evidence differs from the query")
        scoring._verify_completed_approval(query_id)
        inputs = proof["inputs"]
        if not isinstance(inputs, dict) or inputs != json.loads(scoring_definition):
            raise ValueError("isolated holdout replay proof differs from the fixed scoring inputs")
        require_label_release(cohort, inputs.get("label_release"))
    finally:
        if owns_snapshot:
            connection.execute("ROLLBACK")
    dataset_sha, dataset = scoring._artifact(inputs["dataset_id"], "holdout_dataset", "protected")
    prediction_sha, predictions = scoring._artifact(artifact, "holdout_predictions", "protected")
    if (dataset_sha != cohort["dataset_sha256"] or dataset_sha != inputs["dataset_sha256"]
            or prediction_sha != proof["evidence"]["predictions_sha256"]):
        raise ValueError("isolated holdout replay inputs differ from the scoring proof")
    metrics = _replay_metrics(dataset, predictions, cohort["target"], receipt["policy"]["scorer_version"])
    _check_metrics(metrics, receipt["metrics"])
