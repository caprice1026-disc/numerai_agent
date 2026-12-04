"""合成データの単一試行で研究基盤の接続を確認する。"""

import argparse
import hashlib
import json
from pathlib import Path
import tempfile

import pandas as pd

from evaluation.scorer import score
from evaluation.split import split_fold
from models.baseline import train_predict
from orchestrator.budget import Budget
from registry.artifacts import store_file
from registry.store import Registry


TRIAL = "synthetic-v1"
ARTIFACTS = ("toy-model", "toy-predictions", "toy-metrics", "toy-split")


def _code_hash():
    root = Path(__file__).resolve().parent.parent
    paths = ("orchestrator/toy_campaign.py", "orchestrator/budget.py", "registry/store.py",
             "registry/artifacts.py", "evaluation/split.py", "evaluation/scorer.py", "models/baseline.py", "requirements.lock")
    digest = hashlib.sha256()
    for name in paths:
        digest.update(name.encode("utf-8") + b"\0")
        digest.update(hashlib.sha256((root / name).read_bytes()).digest())
    return digest.hexdigest()


def _synthetic():
    records = []
    for day in pd.date_range("2020-01-01", periods=4):
        for ticker in range(80):
            feature_a = ticker / 79
            records.append({"date": day, "numerai_ticker": f"stock-{ticker:02d}",
                            "feature_a": feature_a, "feature_b": (ticker % 7) / 6,
                            "target_jupiter_60": feature_a,
                            "label_start": day, "label_end": day + pd.Timedelta(days=1),
                            "label_available_at": day + pd.Timedelta(days=2)})
    return pd.DataFrame(records)


def _cached(registry):
    for artifact_id in ARTIFACTS:
        if not registry.verify_artifact(artifact_id):
            raise RuntimeError(f"missing or changed artifact: {artifact_id}")
    path = registry.get_artifact("toy-metrics")["path"]
    return json.loads(Path(path).read_text(encoding="utf-8"))


def run(directory):
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    registry = Registry(root / "registry.sqlite")
    try:
        budget = Budget(registry)
        budget.configure(TRIAL, {"trials": 1})
        registry.register_trial(TRIAL, {"hypothesis": "negative predictions perform worse", "seed": 7,
                                       "synthetic": True, "code_sha256": _code_hash()})
        state = registry.get_trial(TRIAL)["state"]
        if state == "succeeded":
            return _cached(registry)
        if state == "running":
            try:
                attempt = registry.get_attempt("toy-attempt")
            except ValueError:
                attempt = None
            if attempt is not None and attempt["status"] == "succeeded":
                metrics = _cached(registry)
                budget.settle("toy-budget", {"trials": 1})
                registry.transition(TRIAL, "toy-completed", "succeeded", {"metrics_artifact": "toy-metrics"})
                return metrics
            if attempt is not None and attempt["status"] != "reserved":
                raise RuntimeError("attempt state is unresolved; no automatic restart")
        elif state != "planned":
            raise RuntimeError(f"trial cannot be restarted automatically: {state}")
        budget.reserve(TRIAL, "toy-budget", {"trials": 1})
        if state == "planned":
            registry.transition(TRIAL, "toy-started", "running", {})
        registry.reserve_attempt("toy-attempt", "toy-request", TRIAL, "train-score", "toy-local-job")
        if not registry.start_attempt("toy-attempt", "toy-local-job"):
            raise RuntimeError("another process owns this attempt")
        try:
            data = _synthetic()
            training, validation, manifest = split_fold(data, "2020-01-03", "2020-01-04", "2020-01-04", "target_jupiter_60")
            baseline, model, resources = train_predict(training, validation, ["feature_a", "feature_b"], "target_jupiter_60", 7)
            candidate = baseline.copy()
            candidate["prediction"] = -candidate["prediction"]
            targets = validation[["date", "numerai_ticker", "target_jupiter_60"]].rename(columns={"target_jupiter_60": "target"})
            metrics = score(targets, candidate, baseline, "toy-corr-v1")
            metrics["resources"] = resources
            with tempfile.TemporaryDirectory(dir=root) as temporary:
                temporary = Path(temporary)
                model_path = temporary / "model.txt"
                model.save_model(str(model_path))
                predictions_path = temporary / "predictions.parquet"
                predictions = baseline.rename(columns={"prediction": "baseline"})
                predictions["candidate"] = candidate["prediction"]
                predictions.to_parquet(predictions_path, index=False)
                metrics_path = temporary / "metrics.json"
                metrics_path.write_text(json.dumps(metrics, ensure_ascii=False, sort_keys=True, allow_nan=False), encoding="utf-8")
                split_path = temporary / "split.json"
                split_path.write_text(json.dumps(manifest, ensure_ascii=False, sort_keys=True, allow_nan=False), encoding="utf-8")
                for artifact_id, kind, source in zip(ARTIFACTS, ("model", "predictions", "metrics", "split"),
                                                     (model_path, predictions_path, metrics_path, split_path)):
                    stored = store_file(source, root / "artifacts")
                    registry.register_artifact(artifact_id, TRIAL, kind, stored["path"], "research")
            registry.finish_attempt("toy-attempt", "succeeded", {"artifacts": list(ARTIFACTS)})
            budget.settle("toy-budget", {"trials": 1})
            registry.transition(TRIAL, "toy-completed", "succeeded", {"metrics_artifact": "toy-metrics"})
            return metrics
        except Exception as exc:
            if registry.get_attempt("toy-attempt")["status"] == "running":
                registry.finish_attempt("toy-attempt", "failed", {"error": str(exc)})
                budget.settle("toy-budget", {"trials": 1})
                registry.transition(TRIAL, "toy-failed", "failed", {"error": str(exc)})
            raise
    finally:
        registry.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    args = parser.parse_args()
    print(json.dumps(run(args.directory), ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
