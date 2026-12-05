"""既露出の固定 train 部分で baseline と scorer の接続を試す。"""

import argparse
import hashlib
import json
from pathlib import Path
import uuid

import numpy as np
import pandas as pd
import pyarrow.parquet as parquet

from contracts.dataset import load_snapshot
from evaluation.scorer import score
from orchestrator.budget import Budget
from orchestrator.container_runner import execute
from orchestrator.real_live_probe import META_SHA, TRAIN_SHA
from registry.artifacts import store_file
from registry.store import Registry


ROOT = Path(__file__).resolve().parent.parent
TARGET = "target_jupiter_60"
TRIAL = "real-retrospective-baseline"


def _checked(path, expected):
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != expected:
        raise ValueError("snapshot hash mismatch")
    return content


def split_exposed(data):
    """固定期間を選択する。時点整合性や label 利用時刻は証明しない。"""
    dates = data["date"]
    training = data.loc[dates.between("2003-01-01", "2003-06-30")].copy()
    validation = data.loc[dates.between("2004-01-01", "2004-03-31")].copy()
    if training.empty or validation.empty or training[TARGET].isna().any() or validation[TARGET].isna().any():
        raise ValueError("fixed training or validation labels are incomplete")
    return training, validation


def run(directory, image_id):
    train_path = ROOT / "data/metadata/train-row-group-0.parquet"
    meta_path = ROOT / "data/metadata/features.json"
    metadata = json.loads(_checked(meta_path, META_SHA))
    small = metadata["feature_sets"]["small"]
    features = [name for name in parquet.read_schema(train_path).names if name in small]
    if len(features) != 100 or set(small) - set(features) != {"feature_country"}:
        raise ValueError("unexpected feature set")
    data = load_snapshot(train_path, TRAIN_SHA, features, TARGET, [])
    training, validation = split_exposed(data)
    root = Path(directory).absolute()
    root.mkdir(parents=False, exist_ok=False)
    inputs, outputs = root / "input", root / "output"
    inputs.mkdir()
    outputs.mkdir()
    training[["date", "numerai_ticker", *features, TARGET]].to_parquet(inputs / "training.parquet", index=False)
    validation[["date", "numerai_ticker", *features]].to_parquet(inputs / "validation.parquet", index=False)
    (inputs / "settings.json").write_text(json.dumps({"features": features, "target": TARGET, "seed": 7}, sort_keys=True), encoding="utf-8")
    for source, target in (("orchestrator/real_research_worker.py", "worker.py"), ("models/baseline.py", "baseline.py")):
        (inputs / target).write_bytes((ROOT / source).read_bytes())
    code = {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in (
        "orchestrator/real_research_probe.py", "orchestrator/real_research_worker.py", "models/baseline.py",
        "contracts/dataset.py", "evaluation/scorer.py", "orchestrator/container_runner.py", "requirements.lock")}
    definition = {"purpose": "exposed retrospective technical probe; not a holdout or point-in-time backtest",
                  "train_snapshot_sha256": TRAIN_SHA, "feature_metadata_sha256": META_SHA, "image_id": image_id,
                  "training_range": ["2003-01-01", "2003-06-30"], "validation_range": ["2004-01-01", "2004-03-31"],
                  "target": TARGET, "seed": 7, "repetitions": 2, "code_sha256": code}
    registry = Registry(root / "registry.sqlite")
    try:
        budget = Budget(registry)
        budget.configure(TRIAL, {"jobs": 1, "wall_seconds": 120})
        registry.register_trial(TRIAL, definition)
        budget.reserve(TRIAL, "baseline-budget", {"jobs": 1, "wall_seconds": 120})
        registry.transition(TRIAL, "baseline-start", "running", {})
        name = "numerai-research-" + uuid.uuid4().hex
        registry.reserve_attempt("baseline-job", "baseline-job", TRIAL, "train", name)
        result = execute(registry, "baseline-job", image_id, inputs, outputs, ["python", "/input/worker.py"], 1, 4096, 120,
                         trusted_image_ids=[image_id])
        if result["exit_code"] != 0 or result["timed_out"]:
            raise RuntimeError("baseline job failed or timed out")
        predictions = [pd.read_parquet(outputs / f"predictions-{i}.parquet") for i in (1, 2)]
        targets = validation[["date", "numerai_ticker", TARGET]].rename(columns={TARGET: "target"})
        metrics = score(targets, predictions[0], predictions[1], "real-exposed-corr-v1")
        first = predictions[0].set_index(["date", "numerai_ticker"]).sort_index()["prediction"]
        second = predictions[1].set_index(["date", "numerai_ticker"]).sort_index()["prediction"]
        if not first.index.equals(second.index):
            raise ValueError("repetition prediction keys differ")
        resources = json.loads((outputs / "resources.json").read_text(encoding="utf-8"))
        report = {"qualification": definition["purpose"], "training_rows": len(training),
                  "validation_rows": len(validation), "training_dates": int(training["date"].nunique()),
                  "validation_dates": int(validation["date"].nunique()), "max_abs_prediction_difference": float(np.max(np.abs(first - second))),
                  "metrics": metrics, "resources": resources, "job": result}
        report_path = root / "report.json"
        report_path.write_text(json.dumps(report, ensure_ascii=False, sort_keys=True, allow_nan=False), encoding="utf-8")
        for path in [report_path, *(outputs / f"{kind}-{i}.{ext}" for kind, ext in (("model", "txt"), ("predictions", "parquet")) for i in (1, 2))]:
            artifact = store_file(path, root / "artifacts")
            registry.register_artifact(path.name, TRIAL, "research_probe", artifact["path"], "research")
        budget.settle("baseline-budget", {"jobs": 1, "wall_seconds": None})
        registry.transition(TRIAL, "baseline-complete", "succeeded", {"report_artifact": "report.json"})
        return report
    finally:
        registry.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    parser.add_argument("image_id")
    args = parser.parse_args()
    result = run(args.directory, args.image_id)
    print(json.dumps({key: result[key] for key in ("qualification", "training_rows", "validation_rows", "validation_dates", "max_abs_prediction_difference")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
