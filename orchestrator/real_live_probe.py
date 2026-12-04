"""固定実データを使うlive予測の技術試験。採点・提出は行わない。"""

import argparse
import hashlib
import io
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as parquet

from contracts.dataset import load_snapshot
from orchestrator.budget import Budget
from orchestrator.container_runner import execute
from orchestrator.isolated_toy import _put
from registry.artifacts import store_file
from registry.store import Registry


ROOT = Path(__file__).resolve().parent.parent
TRAIN_SHA = "c04e759ef10d37e888fcbcc10ca4ab01b2900062eec5f0c1325c22c651b6fef6"
META_SHA = "ee6c00bc9d5cb78aaab986630138512945301a3c588865ad61da5d0dea5ff634"
LIVE_SHA = "0fdbd5528a023c9f6fe296a83ac98a5e18e0510004c49184bf20c8a7eb69596f"
TRIAL = "live-1413-baseline-probe"
ARTIFACTS = ("live-model", "live-package", "live-predictions", "live-training-report")


def _bytes(frame):
    buffer = io.BytesIO()
    frame.to_parquet(buffer, index=False)
    return buffer.getvalue()


def _checked(path, expected):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError(f"snapshot hash mismatch: {path.name}")
    return data


def validate_predictions(live, predictions, expected):
    if (not predictions.columns.is_unique or not {"date", "numerai_ticker", "prediction"}.issubset(predictions.columns)
            or predictions["numerai_ticker"].duplicated().any() or len(predictions) != len(live)
            or set(predictions["numerai_ticker"]) != set(live["numerai_ticker"])
            or not pd.api.types.is_numeric_dtype(predictions["prediction"])
            or pd.api.types.is_bool_dtype(predictions["prediction"])
            or pd.api.types.is_complex_dtype(predictions["prediction"])
            or not np.isfinite(predictions["prediction"]).all()
            or not predictions["prediction"].between(0, 1, inclusive="right").all()):
        raise ValueError("official predictions have invalid coverage or values")
    dates = pd.to_datetime(predictions["date"], errors="raise", utc=True)
    if dates.isna().any() or not (dates == dates.dt.normalize()).all() or set(dates.dt.strftime("%Y-%m-%d")) != {"2026-12-03"}:
        raise ValueError("official predictions have invalid dates")
    left = predictions.set_index("numerai_ticker")["prediction"].sort_index()
    right = expected.set_index("numerai_ticker")["prediction"].sort_index()
    if not left.index.equals(right.index) or not np.allclose(left, right, rtol=0, atol=1e-12):
        raise ValueError("official predictions differ from local inference")


def run(directory, training_image, inference_image):
    root = Path(directory).resolve()
    root.mkdir(parents=True, exist_ok=True)
    train_path = ROOT / "data/metadata/train-row-group-0.parquet"
    meta_path = ROOT / "data/metadata/features.json"
    live_path = ROOT / "data/metadata/live-round-1413.parquet"
    metadata = json.loads(_checked(meta_path, META_SHA))
    _checked(live_path, LIVE_SHA)
    small = metadata["feature_sets"]["small"]
    features = [name for name in parquet.read_schema(train_path).names if name in small]
    if set(small) - set(features) != {"feature_country"} or len(features) != 100:
        raise ValueError("unexpected feature set")
    training = load_snapshot(train_path, TRAIN_SHA, features, "target_jupiter_60", [])
    live = pd.read_parquet(live_path, columns=["date", "numerai_ticker", *features])
    _checked(live_path, LIVE_SHA)
    if (live.empty or live[["date", "numerai_ticker"]].isna().any().any()
            or live["numerai_ticker"].duplicated().any()
            or set(pd.to_datetime(live["date"], errors="raise").dt.strftime("%Y-%m-%d")) != {"2026-12-03"}):
        raise ValueError("unexpected live date or ticker keys")
    training = training[["date", "numerai_ticker", *features, "target_jupiter_60"]]
    settings = {"features": features, "seed": 7}
    source_files = ("orchestrator/real_live_probe.py", "orchestrator/real_live_worker.py", "models/baseline.py",
                    "deployment/predict.py", "deployment/package.py", "orchestrator/container_runner.py",
                    "contracts/dataset.py", "requirements.lock")
    code = hashlib.sha256()
    for name in source_files:
        code.update(name.encode() + b"\0" + hashlib.sha256((ROOT / name).read_bytes()).digest())
    registry = Registry(root / "registry.sqlite")
    try:
        budget = Budget(registry)
        budget.configure(TRIAL, {"jobs": 2, "wall_seconds": 240})
        registry.register_trial(TRIAL, {"round": 1413, "train_sha256": TRAIN_SHA, "live_sha256": LIVE_SHA,
                                       "features_sha256": META_SHA, "code_sha256": code.hexdigest(),
                                       "training_image": training_image, "inference_image": inference_image})
        state = registry.get_trial(TRIAL)["state"]
        if state == "succeeded":
            if not all(registry.verify_artifact(name) for name in ARTIFACTS):
                raise RuntimeError("cached artifact is missing or changed")
            return {"round": 1413, "rows": len(live), "artifacts": {name: registry.get_artifact(name)["sha256"] for name in ARTIFACTS}}
        if state not in ("planned", "running"):
            raise RuntimeError(f"trial cannot be restarted: {state}")
        budget.reserve(TRIAL, "live-budget", {"jobs": 2, "wall_seconds": 240})
        if state == "planned":
            registry.transition(TRIAL, "live-started", "running", {})
        inputs, outputs = root / "train-input", root / "train-output"
        inputs.mkdir(exist_ok=True)
        outputs.mkdir(exist_ok=True)
        if inputs.is_symlink() or outputs.is_symlink():
            raise ValueError("job directories must not be symbolic links")
        deployment = inputs / "deployment"
        deployment.mkdir(exist_ok=True)
        if deployment.is_symlink():
            raise ValueError("deployment input must not be a symbolic link")
        files = {"training.parquet": _bytes(training), "live.parquet": _bytes(live),
                 "settings.json": json.dumps(settings, sort_keys=True).encode(),
                 "baseline.py": (ROOT / "models/baseline.py").read_bytes(),
                 "worker.py": (ROOT / "orchestrator/real_live_worker.py").read_bytes(),
                 "deployment/__init__.py": b"", "deployment/predict.py": (ROOT / "deployment/predict.py").read_bytes(),
                 "deployment/package.py": (ROOT / "deployment/package.py").read_bytes()}
        for name, content in files.items():
            _put(inputs / name, content)
        if {path.relative_to(inputs).as_posix() for path in inputs.rglob("*") if path.is_file()} != set(files):
            raise ValueError("unexpected training input")
        suffix = hashlib.sha256(str(root).encode()).hexdigest()[:20]
        registry.reserve_attempt("live-train", "live-train", TRIAL, "training", "numerai-live-train-" + suffix)
        result = execute(registry, "live-train", training_image, inputs, outputs, ["python", "/input/worker.py"],
                         1, 4096, 120, trusted_image_ids=[training_image])
        if result["exit_code"] != 0 or result["timed_out"]:
            raise RuntimeError("live training job failed; inspect its attempt")
        inference_inputs, inference_outputs = root / "inference-input", root / "inference-output"
        inference_inputs.mkdir(exist_ok=True)
        inference_outputs.mkdir(exist_ok=True)
        if inference_inputs.is_symlink() or inference_outputs.is_symlink():
            raise ValueError("job directories must not be symbolic links")
        _put(inference_inputs / "predict.pkl", (outputs / "predict.pkl").read_bytes())
        _put(inference_inputs / "live.parquet", _bytes(live))
        _put(inference_inputs / "benchmark.parquet", _bytes(live[["numerai_ticker", "date"]]))
        if {path.name for path in inference_inputs.iterdir()} != {"predict.pkl", "live.parquet", "benchmark.parquet"}:
            raise ValueError("unexpected inference input")
        registry.reserve_attempt("live-inference", "live-inference", TRIAL, "inference", "numerai-live-predict-" + suffix)
        result = execute(registry, "live-inference", inference_image, inference_inputs, inference_outputs,
                         ["--model", "/input/predict.pkl", "--dataset", "/input/live.parquet",
                          "--benchmarks", "/input/benchmark.parquet", "--output_dir", "/output"],
                         1, 4096, 120, trusted_image_ids=[inference_image])
        if result["exit_code"] != 0 or result["timed_out"]:
            raise RuntimeError("official inference job failed; inspect its attempt")
        prediction_files = list(inference_outputs.glob("live_predictions-*.csv"))
        if len(prediction_files) != 1 or prediction_files[0].is_symlink():
            raise ValueError("expected exactly one official prediction file")
        predictions = pd.read_csv(prediction_files[0])
        expected = pd.read_csv(outputs / "expected.csv")
        validate_predictions(live, predictions, expected)
        for artifact_id, kind, path in zip(ARTIFACTS, ("model", "package", "predictions", "report"),
                                           (outputs / "model.txt", outputs / "predict.pkl", prediction_files[0], outputs / "training.json")):
            artifact = store_file(path, root / "artifacts")
            registry.register_artifact(artifact_id, TRIAL, kind, artifact["path"], "research")
        budget.settle("live-budget", {"jobs": 2, "wall_seconds": None})
        registry.transition(TRIAL, "live-completed", "succeeded", {"prediction_artifact": "live-predictions"})
        return {"round": 1413, "rows": len(live), "artifacts": {name: registry.get_artifact(name)["sha256"] for name in ARTIFACTS}}
    finally:
        registry.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    parser.add_argument("training_image")
    parser.add_argument("inference_image")
    args = parser.parse_args()
    print(json.dumps(run(args.directory, args.training_image, args.inference_image), indent=2))


if __name__ == "__main__":
    main()
