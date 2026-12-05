"""既露出の実データで固定 baseline と 7-leaf 候補を比較する。"""

import argparse
import hashlib
import json
from pathlib import Path
import sqlite3
import uuid

import pandas as pd
import pyarrow.parquet as parquet

from contracts.dataset import load_snapshot
from evaluation.scorer import score
from orchestrator.budget import Budget
from orchestrator.container_runner import execute
from orchestrator.real_live_probe import META_SHA, TRAIN_SHA
from orchestrator.real_research_probe import ROOT, TARGET, _checked, split_exposed
from registry.artifacts import store_file
from registry.store import Registry


TRIAL = "real-retrospective-leaves-7"


def _digest(content):
    return hashlib.sha256(content).hexdigest()


def verified_baseline(source, image_id):
    """既存 snapshot、入力、固定コード、完了 job と登録成果物を照合する。"""
    source = Path(source).resolve(strict=True)
    train_path = ROOT / "data/metadata/train-row-group-0.parquet"
    metadata = json.loads(_checked(ROOT / "data/metadata/features.json", META_SHA))
    small = metadata["feature_sets"]["small"]
    features = [name for name in parquet.read_schema(train_path).names if name in small]
    if len(features) != 100 or set(small) - set(features) != {"feature_country"}:
        raise ValueError("unexpected feature set")
    training, validation = split_exposed(load_snapshot(train_path, TRAIN_SHA, features, TARGET, []))
    inputs, outputs = source / "input", source / "output"
    expected_settings = {"features": features, "target": TARGET, "seed": 7}
    if json.loads((inputs / "settings.json").read_text(encoding="utf-8")) != expected_settings:
        raise ValueError("baseline settings changed")
    for name, original in (("worker.py", "orchestrator/real_research_worker.py"), ("baseline.py", "models/baseline.py")):
        if (inputs / name).read_bytes() != (ROOT / original).read_bytes():
            raise ValueError("baseline input code changed")
    try:
        pd.testing.assert_frame_equal(pd.read_parquet(inputs / "training.parquet"),
                                      training[["date", "numerai_ticker", *features, TARGET]].reset_index(drop=True), check_exact=True)
        pd.testing.assert_frame_equal(pd.read_parquet(inputs / "validation.parquet"),
                                      validation[["date", "numerai_ticker", *features]].reset_index(drop=True), check_exact=True)
    except AssertionError as exc:
        raise ValueError("baseline inputs do not match snapshot") from exc
    database = source / "registry.sqlite"
    if database.is_symlink() or not database.is_file():
        raise ValueError("baseline registry is unavailable")
    registry = Registry.__new__(Registry)
    registry.connection = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, isolation_level=None)
    try:
        registry.connection.execute("BEGIN")
        trial = registry.get_trial("real-retrospective-baseline")
        definition = trial["definition"]
        if (trial["state"] != "succeeded" or definition.get("train_snapshot_sha256") != TRAIN_SHA
                or definition.get("feature_metadata_sha256") != META_SHA or definition.get("image_id") != image_id
                or definition.get("target") != TARGET or definition.get("seed") != 7 or definition.get("repetitions") != 2
                or definition.get("training_range") != ["2003-01-01", "2003-06-30"]
                or definition.get("validation_range") != ["2004-01-01", "2004-03-31"]):
            raise ValueError("baseline trial definition differs")
        for name, digest in definition["code_sha256"].items():
            if name not in {"orchestrator/real_research_probe.py", "orchestrator/real_research_worker.py", "models/baseline.py",
                            "contracts/dataset.py", "evaluation/scorer.py", "orchestrator/container_runner.py", "requirements.lock"}:
                raise ValueError("unexpected baseline code")
            if _digest((ROOT / name).read_bytes()) != digest:
                raise ValueError("baseline code changed")
        if len(definition["code_sha256"]) != 7:
            raise ValueError("baseline code evidence is incomplete")
        for name in ("model-1.txt", "predictions-1.parquet", "report.json"):
            if not registry.verify_artifact(name):
                raise ValueError("baseline artifact missing or changed")
            actual = source / (name if name == "report.json" else "output/" + name)
            if _digest(actual.read_bytes()) != registry.get_artifact(name)["sha256"]:
                raise ValueError("baseline output differs from artifact")
        attempt = registry.get_attempt("baseline-job")
        if attempt["status"] != "succeeded":
            raise ValueError("baseline job is not complete")
        evidence = execute(registry, "baseline-job", image_id, inputs, outputs, ["python", "/input/worker.py"],
                           1, 4096, 120, trusted_image_ids=[image_id])
        if evidence != attempt["result"] or evidence.get("exit_code") != 0 or evidence.get("timed_out"):
            raise ValueError("baseline job evidence differs")
        return {"features": features, "training": training, "validation": validation,
                "settings": expected_settings, "job": evidence,
                "input_sha256": {name: _digest((inputs / name).read_bytes()) for name in
                                 ("training.parquet", "validation.parquet", "settings.json", "baseline.py")},
                "model_sha256": registry.get_artifact("model-1.txt")["sha256"],
                "predictions_sha256": registry.get_artifact("predictions-1.parquet")["sha256"],
                "report_sha256": registry.get_artifact("report.json")["sha256"]}
    finally:
        registry.close()


def run(source_directory, directory, image_id):
    source = Path(source_directory).resolve(strict=True)
    baseline = verified_baseline(source, image_id)
    root = Path(directory).absolute()
    root.mkdir(parents=False, exist_ok=False)
    inputs, outputs = root / "input", root / "output"
    inputs.mkdir()
    outputs.mkdir()
    for name in ("training.parquet", "validation.parquet", "settings.json", "baseline.py"):
        content = (source / "input" / name).read_bytes()
        if _digest(content) != baseline["input_sha256"][name]:
            raise ValueError("baseline input changed while staging candidate")
        (inputs / name).write_bytes(content)
    (inputs / "worker.py").write_bytes((ROOT / "orchestrator/real_research_candidate_worker.py").read_bytes())
    definition = {"purpose": "exposed retrospective comparison; not a holdout or point-in-time backtest",
                  "hypothesis": "smaller trees may reduce overfitting", "candidate_num_leaves": 7, "baseline_num_leaves": 15,
                  "source_directory": str(source), "source_job": baseline["job"], "image_id": image_id,
                  "train_snapshot_sha256": TRAIN_SHA, "feature_metadata_sha256": META_SHA,
                  "baseline_model_sha256": baseline["model_sha256"], "baseline_predictions_sha256": baseline["predictions_sha256"],
                  "baseline_report_sha256": baseline["report_sha256"],
                  "candidate_worker_sha256": _digest((inputs / "worker.py").read_bytes()),
                  "input_sha256": baseline["input_sha256"],
                  "controller_code_sha256": {name: _digest((ROOT / name).read_bytes()) for name in (
                      "orchestrator/real_research_comparison.py", "orchestrator/container_runner.py",
                      "orchestrator/budget.py", "registry/store.py", "registry/artifacts.py", "evaluation/scorer.py")}}
    registry = Registry(root / "registry.sqlite")
    try:
        budget = Budget(registry)
        budget.configure(TRIAL, {"jobs": 1, "wall_seconds": 120})
        registry.register_trial(TRIAL, definition)
        budget.reserve(TRIAL, "candidate-budget", {"jobs": 1, "wall_seconds": 120})
        registry.transition(TRIAL, "candidate-start", "running", {})
        name = "numerai-candidate-" + uuid.uuid4().hex
        registry.reserve_attempt("candidate-job", "candidate-job", TRIAL, "train", name)
        result = execute(registry, "candidate-job", image_id, inputs, outputs, ["python", "/input/worker.py"],
                         1, 4096, 120, trusted_image_ids=[image_id])
        if result["exit_code"] != 0 or result["timed_out"]:
            raise RuntimeError("candidate job failed or timed out")
        candidate = pd.read_parquet(outputs / "predictions.parquet")
        baseline_prediction_bytes = _checked(source / "output/predictions-1.parquet", baseline["predictions_sha256"])
        from io import BytesIO
        base = pd.read_parquet(BytesIO(baseline_prediction_bytes))
        targets = baseline["validation"][["date", "numerai_ticker", TARGET]].rename(columns={TARGET: "target"})
        metrics = score(targets, candidate, base, "real-exposed-corr-v1")
        resources = json.loads((outputs / "resources.json").read_text(encoding="utf-8"))
        if resources.get("parameters", {}).get("num_leaves") != 7:
            raise ValueError("candidate used unexpected parameters")
        report = {"qualification": definition["purpose"], "hypothesis": definition["hypothesis"],
                  "training_rows": len(baseline["training"]), "validation_rows": len(baseline["validation"]),
                  "metrics": metrics, "resources": resources, "job": result}
        report_path = root / "report.json"
        report_path.write_text(json.dumps(report, ensure_ascii=False, sort_keys=True, allow_nan=False), encoding="utf-8")
        for artifact_id, path in (("report", report_path), ("candidate-model", outputs / "model.txt"),
                                  ("candidate-predictions", outputs / "predictions.parquet"),
                                  ("baseline-model", source / "output/model-1.txt"),
                                  ("baseline-predictions", source / "output/predictions-1.parquet")):
            stored = store_file(path, root / "artifacts")
            if artifact_id == "baseline-model" and stored["sha256"] != baseline["model_sha256"]:
                raise ValueError("baseline model changed while recording")
            if artifact_id == "baseline-predictions" and stored["sha256"] != baseline["predictions_sha256"]:
                raise ValueError("baseline predictions changed while recording")
            registry.register_artifact(artifact_id, TRIAL, "research_probe", stored["path"], "research")
        budget.settle("candidate-budget", {"jobs": 1, "wall_seconds": None})
        registry.transition(TRIAL, "candidate-complete", "succeeded", {"report_artifact": "report"})
        return report
    finally:
        registry.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_directory")
    parser.add_argument("directory")
    parser.add_argument("image_id")
    args = parser.parse_args()
    report = run(args.source_directory, args.directory, args.image_id)
    print(json.dumps({"qualification": report["qualification"], "days": len(report["metrics"]["daily"]),
                      "mean_difference": report["metrics"]["mean_difference"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
