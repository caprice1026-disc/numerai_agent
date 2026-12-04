"""合成 Holdout の特徴量だけを Docker へ渡す試作。"""

import hashlib
from io import BytesIO
import json
from pathlib import Path

import pandas as pd

from orchestrator.container_runner import execute
from registry.store import _identifier


ROOT = Path(__file__).resolve().parent.parent


def run(registry, trial_id, query_id, image_id, directory, data, candidate, baseline, features, missing_features, runtime):
    """正解列を渡さず推論し、予測と実行証拠を返す。実 Holdout の隔離証明ではない。"""
    _identifier(trial_id, "trial_id")
    _identifier(query_id, "query_id")
    keys = ["date", "numerai_ticker"]
    if (not isinstance(data, pd.DataFrame) or data.empty or not data.columns.is_unique
            or not isinstance(features, list) or not features
            or any(not isinstance(name, str) or not name.startswith("feature_") for name in features)
            or len(features) != len(set(features)) or not set(keys + features).issubset(data.columns)):
        raise ValueError("invalid feature-only input specification")
    if (not isinstance(missing_features, list) or any(not isinstance(x, str) for x in missing_features)
            or len(missing_features) != len(set(missing_features)) or not set(missing_features).issubset(features)):
        raise ValueError("invalid missing feature policy")
    if not isinstance(candidate, bytes) or not isinstance(baseline, bytes) or not candidate or not baseline:
        raise ValueError("models must be non-empty byte strings")
    if (not isinstance(runtime, dict) or set(runtime) != {"python", "lightgbm", "cloudpickle"}
            or any(not isinstance(value, str) or not value for value in runtime.values())):
        raise ValueError("invalid inference runtime")
    root = Path(directory).absolute()
    root.mkdir(parents=False, exist_ok=False)
    inputs, outputs = root / "input", root / "output"
    inputs.mkdir()
    outputs.mkdir()
    buffer = BytesIO()
    data.loc[:, keys + features].to_parquet(buffer, index=False)
    contents = {"features.parquet": buffer.getvalue(), "candidate.txt": candidate, "baseline.txt": baseline,
                "worker.py": (ROOT / "orchestrator/holdout_inference_worker.py").read_bytes(),
                "predict.py": (ROOT / "deployment/predict.py").read_bytes(),
                "settings.json": json.dumps({"features": features, "missing_features": missing_features,
                                             "runtime": runtime}, sort_keys=True, separators=(",", ":")).encode()}
    for name, content in contents.items():
        (inputs / name).write_bytes(content)
    name = "numerai-holdout-" + hashlib.sha256((str(root) + "\0" + query_id).encode()).hexdigest()[:24]
    attempt_id = "holdout-inference:" + query_id
    registry.reserve_attempt(attempt_id, attempt_id, trial_id, "holdout-inference", name)
    result = execute(registry, attempt_id, image_id, inputs, outputs, ["python", "/input/worker.py"],
                     1, 2048, 90, enforce_deadline=True, trusted_image_ids=[image_id])
    if result["exit_code"] != 0 or result["timed_out"]:
        raise RuntimeError("feature-only inference failed")
    path = outputs / "predictions.parquet"
    if (path.is_symlink() or not path.is_file() or {item.name for item in outputs.iterdir()} != {path.name}):
        raise ValueError("inference output is missing or unexpected")
    payload = path.read_bytes()
    predictions = pd.read_parquet(BytesIO(payload))
    if predictions.columns.tolist() != keys + ["candidate", "baseline"]:
        raise ValueError("invalid prediction columns")
    return predictions, {"attempt_id": attempt_id, "job_name": name, "runner": result,
                         "input_sha256": {name: hashlib.sha256(content).hexdigest() for name, content in contents.items()},
                         "predictions_sha256": hashlib.sha256(payload).hexdigest()}
