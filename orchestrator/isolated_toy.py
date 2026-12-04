"""予算・隔離runner・固定scorerを合成データで接続する。"""

import argparse
import hashlib
import json
from pathlib import Path
import tempfile

import pandas as pd

from evaluation.scorer import score
from evaluation.split import split_fold
from orchestrator.budget import Budget
from orchestrator.container_runner import execute
from orchestrator.toy_campaign import _synthetic
from registry.artifacts import store_file
from registry.store import Registry


TRIAL = "isolated-synthetic-v1"
ATTEMPT = "isolated-training"
ARTIFACTS = ("isolated-model", "isolated-predictions", "isolated-metrics")


def _put(path, content):
    if path.exists():
        if path.is_symlink() or path.read_bytes() != content:
            raise ValueError(f"existing input differs: {path.name}")
    else:
        with path.open("xb") as stream:
            stream.write(content)


def run(directory, image_id, transform="invert"):
    if transform not in ("identity", "invert"):
        raise ValueError("unsupported synthetic transform")
    root = Path(directory).resolve()
    root.mkdir(parents=True, exist_ok=True)
    inputs = root / "input"
    outputs = root / "output"
    inputs.mkdir(exist_ok=True)
    outputs.mkdir(exist_ok=True)
    source = Path(__file__).resolve().parent.parent
    training, validation, _ = split_fold(_synthetic(), "2020-01-03", "2020-01-04", "2020-01-04", "target_jupiter_60")
    keys = ["date", "numerai_ticker"]
    features = ["feature_a", "feature_b"]
    files = {
        "training.csv": training[keys + features + ["target_jupiter_60"]].to_csv(index=False).encode(),
        "validation.csv": validation[keys + features].to_csv(index=False).encode(),
        "baseline.py": (source / "models/baseline.py").read_bytes(),
        "worker.py": (source / "orchestrator/isolated_toy_worker.py").read_bytes(),
    }
    if set(path.name for path in inputs.iterdir()) - set(files):
        raise ValueError("unexpected file in isolated input")
    for name, content in files.items():
        _put(inputs / name, content)
    code_hash = hashlib.sha256()
    for name in ("orchestrator/isolated_toy.py", "orchestrator/isolated_toy_worker.py", "orchestrator/toy_campaign.py",
                 "orchestrator/container_runner.py", "orchestrator/budget.py", "models/baseline.py",
                 "evaluation/scorer.py", "evaluation/split.py", "registry/store.py", "registry/artifacts.py", "requirements.lock"):
        code_hash.update(name.encode("utf-8") + b"\0")
        code_hash.update(hashlib.sha256((source / name).read_bytes()).digest())
    registry = Registry(root / "registry.sqlite")
    try:
        budget = Budget(registry)
        budget.configure(TRIAL, {"trials": 1, "wall_seconds": 120})
        registry.register_trial(TRIAL, {"synthetic": True, "image": image_id, "transform": transform, "code_sha256": code_hash.hexdigest()})
        state = registry.get_trial(TRIAL)["state"]
        if state == "succeeded":
            if not all(registry.verify_artifact(name) for name in ARTIFACTS):
                raise RuntimeError("cached artifact is missing or changed")
            return json.loads(Path(registry.get_artifact("isolated-metrics")["path"]).read_text(encoding="utf-8"))
        if state not in ("planned", "running"):
            raise RuntimeError(f"trial cannot be restarted: {state}")
        budget.reserve(TRIAL, "isolated-budget", {"trials": 1, "wall_seconds": 120})
        if state == "planned":
            registry.transition(TRIAL, "isolated-started", "running", {})
        name = "numerai-toy-" + hashlib.sha256(str(root).encode()).hexdigest()[:24]
        registry.reserve_attempt(ATTEMPT, "isolated-request", TRIAL, "train", name)
        result = execute(registry, ATTEMPT, image_id, inputs, outputs, ["python", "/input/worker.py"],
                         1, 1024, 120, trusted_image_ids=[image_id])
        if result["exit_code"] != 0 or result["timed_out"]:
            budget.settle("isolated-budget", {"trials": 1, "wall_seconds": None})
            registry.transition(TRIAL, "isolated-failed", "failed", {"job": result})
            raise RuntimeError("isolated training failed")
        predictions = pd.read_csv(outputs / "predictions.csv")
        predictions["date"] = pd.to_datetime(predictions["date"], utc=True, errors="raise")
        candidate = predictions.copy()
        if transform == "invert":
            candidate["prediction"] = -candidate["prediction"]
        targets = validation[keys + ["target_jupiter_60"]].rename(columns={"target_jupiter_60": "target"})
        metrics = score(targets, candidate, predictions, "toy-corr-v1")
        with tempfile.TemporaryDirectory(dir=root) as temporary:
            metrics_path = Path(temporary) / "metrics.json"
            metrics_path.write_text(json.dumps(metrics, sort_keys=True, allow_nan=False), encoding="utf-8")
            for artifact_id, kind, path in zip(ARTIFACTS, ("model", "predictions", "metrics"),
                                               (outputs / "model.txt", outputs / "predictions.csv", metrics_path)):
                stored = store_file(path, root / "artifacts")
                registry.register_artifact(artifact_id, TRIAL, kind, stored["path"], "research")
        budget.settle("isolated-budget", {"trials": 1, "wall_seconds": None})
        registry.transition(TRIAL, "isolated-completed", "succeeded", {"metrics_artifact": "isolated-metrics"})
        return metrics
    finally:
        registry.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    parser.add_argument("image_id", help="explicitly trusted local image SHA-256 ID")
    args = parser.parse_args()
    print(json.dumps(run(args.directory, args.image_id), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
