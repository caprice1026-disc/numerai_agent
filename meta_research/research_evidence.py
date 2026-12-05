"""既露出の実研究 trial を再照合し、限定された開発用資料を作る。"""

import argparse
import hashlib
from io import BytesIO
import json
from pathlib import Path
import sqlite3

import lightgbm as lgb
import numpy as np
import pandas as pd

from evaluation.scorer import score
from orchestrator.container_runner import execute
from orchestrator.real_live_probe import META_SHA, TRAIN_SHA
from orchestrator.real_research_comparison import ROOT, TARGET, TRIAL, _digest, verified_baseline
from registry.store import Registry, _json


def _artifact(registry, artifact_id, expected_path):
    item = registry.get_artifact(artifact_id)
    if item["trial_id"] != TRIAL or item["kind"] != "research_probe" or item["visibility"] != "research":
        raise ValueError("unexpected research artifact identity")
    if not registry.verify_artifact(artifact_id):
        raise ValueError("research artifact missing or changed")
    content = expected_path.read_bytes()
    if len(content) != item["size_bytes"] or _digest(content) != item["sha256"]:
        raise ValueError("research output differs from registered artifact")
    return content, item["sha256"]


def build(baseline_directory, comparison_directory):
    """保存済み trial を変更せず再照合し、研究開発用の集約を返す。"""
    source = Path(baseline_directory).resolve(strict=True)
    root = Path(comparison_directory).resolve(strict=True)
    database = root / "registry.sqlite"
    if database.is_symlink() or not database.is_file():
        raise ValueError("research registry is unavailable")
    registry = Registry.__new__(Registry)
    registry.connection = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, isolation_level=None)
    try:
        registry.connection.execute("BEGIN")
        trial = registry.get_trial(TRIAL)
        definition = trial["definition"]
        if (trial["state"] != "succeeded" or definition.get("source_directory") != str(source)
                or definition.get("train_snapshot_sha256") != TRAIN_SHA
                or definition.get("feature_metadata_sha256") != META_SHA
                or definition.get("baseline_num_leaves") != 15 or definition.get("candidate_num_leaves") != 7
                or definition.get("purpose") != "exposed retrospective comparison; not a holdout or point-in-time backtest"):
            raise ValueError("research trial definition differs")
        image_id = definition.get("image_id")
        baseline = verified_baseline(source, image_id)
        if (definition.get("source_job") != baseline["job"] or definition.get("baseline_model_sha256") != baseline["model_sha256"]
                or definition.get("baseline_predictions_sha256") != baseline["predictions_sha256"]
                or definition.get("baseline_report_sha256") != baseline["report_sha256"]):
            raise ValueError("baseline provenance does not match research trial")
        inputs, outputs = root / "input", root / "output"
        for name, digest in baseline["input_sha256"].items():
            if _digest((inputs / name).read_bytes()) != digest:
                raise ValueError("candidate inputs differ from baseline")
        worker_hash = _digest((inputs / "worker.py").read_bytes())
        if (worker_hash != definition.get("candidate_worker_sha256")
                or worker_hash != _digest((ROOT / "orchestrator/real_research_candidate_worker.py").read_bytes())):
            raise ValueError("candidate worker differs")
        scorer_hash = _digest((ROOT / "evaluation/scorer.py").read_bytes())
        controller = definition.get("controller_code_sha256")
        if controller is None:
            if definition.get("scorer_sha256") != scorer_hash:
                raise ValueError("scorer code differs")
            controller_status = "not recorded at trial start"
        else:
            if (not isinstance(controller, dict) or controller.get("evaluation/scorer.py") != scorer_hash
                    or any(not isinstance(name, str) or name not in {
                        "orchestrator/real_research_comparison.py", "orchestrator/container_runner.py", "orchestrator/budget.py",
                        "registry/store.py", "registry/artifacts.py", "evaluation/scorer.py"} for name in controller)
                    or len(controller) != 6
                    or any(_digest((ROOT / name).read_bytes()) != digest for name, digest in controller.items())):
                raise ValueError("controller code evidence differs")
            if definition.get("input_sha256") != baseline["input_sha256"]:
                raise ValueError("trial input evidence differs")
            controller_status = "recorded and matched"
        attempt = registry.get_attempt("candidate-job")
        if attempt["status"] != "succeeded":
            raise ValueError("candidate job is not complete")
        job = execute(registry, "candidate-job", image_id, inputs, outputs, ["python", "/input/worker.py"],
                      1, 4096, 120, trusted_image_ids=[image_id])
        if job != attempt["result"] or job.get("exit_code") != 0 or job.get("timed_out"):
            raise ValueError("candidate job evidence differs")
        report_bytes, report_hash = _artifact(registry, "report", root / "report.json")
        candidate_model, candidate_model_hash = _artifact(registry, "candidate-model", outputs / "model.txt")
        candidate_bytes, candidate_hash = _artifact(registry, "candidate-predictions", outputs / "predictions.parquet")
        baseline_model, baseline_model_hash = _artifact(registry, "baseline-model", source / "output/model-1.txt")
        baseline_bytes, baseline_hash = _artifact(registry, "baseline-predictions", source / "output/predictions-1.parquet")
        if (baseline_model_hash != baseline["model_sha256"] or baseline_hash != baseline["predictions_sha256"]):
            raise ValueError("baseline artifact binding differs")
        report = json.loads(report_bytes)
        resources = json.loads((outputs / "resources.json").read_text(encoding="utf-8"))
        if (report.get("qualification") != definition["purpose"] or report.get("hypothesis") != definition.get("hypothesis")
                or report.get("job") != job or report.get("resources") != resources
                or resources.get("parameters", {}).get("num_leaves") != 7
                or report.get("training_rows") != len(baseline["training"])
                or report.get("validation_rows") != len(baseline["validation"])):
            raise ValueError("research report does not match trial")
        candidate = pd.read_parquet(BytesIO(candidate_bytes))
        base = pd.read_parquet(BytesIO(baseline_bytes))
        validation = baseline["validation"]
        targets = validation[["date", "numerai_ticker", TARGET]].rename(columns={TARGET: "target"})
        metrics = score(targets, candidate, base, "real-exposed-corr-v1")
        if report.get("metrics") != metrics:
            raise ValueError("recomputed metrics differ from report")
        max_errors = []
        keys = validation[["date", "numerai_ticker"]].reset_index(drop=True)
        for model_content, predictions in ((baseline_model, base), (candidate_model, candidate)):
            model = lgb.Booster(model_str=model_content.decode("utf-8"))
            values = model.predict(validation[baseline["features"]], num_threads=1)
            expected = keys.copy()
            expected["expected"] = values
            paired = expected.merge(predictions, on=["date", "numerai_ticker"], validate="one_to_one")
            if len(paired) != len(expected):
                raise ValueError("model prediction keys differ")
            error = float(np.max(np.abs(paired["expected"] - paired["prediction"])))
            if not np.isfinite(error) or error > 1e-12:
                raise ValueError("model predictions differ from saved output")
            max_errors.append(error)
        budget = registry.connection.execute(
            "SELECT reserved_json, actual_json FROM budget_reservations WHERE reservation_id = ? AND campaign_id = ?",
            ("candidate-budget", TRIAL)).fetchone()
        if budget is None or json.loads(budget[0]) != {"jobs": 1, "wall_seconds": 120}:
            raise ValueError("candidate budget reservation differs")
        actual = json.loads(budget[1]) if budget[1] else None
        if actual != {"jobs": 1, "wall_seconds": None}:
            raise ValueError("candidate budget settlement differs")
        daily = metrics["daily"]
        return {"version": "research-evidence-v1", "kind": "development evidence from exposed data",
                "qualification": definition["purpose"], "hypothesis": definition["hypothesis"],
                "baseline_num_leaves": 15, "candidate_num_leaves": 7,
                "training_rows": len(baseline["training"]), "validation_rows": len(validation), "validation_days": len(daily),
                "baseline_mean_corr": float(np.mean([row["baseline"] for row in daily])),
                "candidate_mean_corr": float(np.mean([row["candidate"] for row in daily])),
                "mean_difference": metrics["mean_difference"],
                "candidate_better_days": sum(row["difference"] > 0 for row in daily),
                "baseline_better_days": sum(row["difference"] < 0 for row in daily),
                "artifact_sha256": {"report": report_hash, "baseline_model": baseline_model_hash,
                                    "baseline_predictions": baseline_hash, "candidate_model": candidate_model_hash,
                                    "candidate_predictions": candidate_hash},
                "snapshot_sha256": TRAIN_SHA, "coverage_sha256": metrics["key_sha256"],
                "baseline_job_spec_sha256": baseline["job"]["spec_sha256"], "candidate_job_spec_sha256": job["spec_sha256"],
                "scorer_sha256": scorer_hash, "numerai_tools_version": metrics["numerai_tools_version"],
                "recomputed_prediction_max_errors": max_errors, "verification_lightgbm_version": lgb.__version__,
                "candidate_job_budget": {"reserved": json.loads(budget[0]), "actual": actual},
                "controller_code": controller_status,
                "limitations": ["already exposed data", "historical availability not verified",
                                "not an independent meta suite or model holdout", "wall-clock usage unknown",
                                "local hashes do not prove isolation or protect against the same OS account",
                                "no automatic selection or promotion"]}
    finally:
        registry.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline_directory")
    parser.add_argument("comparison_directory")
    parser.add_argument("output")
    args = parser.parse_args()
    evidence = build(args.baseline_directory, args.comparison_directory)
    content = (_json(evidence) + "\n").encode("utf-8")
    with Path(args.output).open("xb") as stream:
        stream.write(content)
    print(json.dumps({"sha256": hashlib.sha256(content).hexdigest(), "validation_days": evidence["validation_days"],
                      "controller_code": evidence["controller_code"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
