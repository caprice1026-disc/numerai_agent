"""合成 Holdout の特徴量だけを Docker へ渡す試作。"""

import hashlib
from io import BytesIO
import json
from pathlib import Path
import stat

import pandas as pd

from orchestrator.container_runner import execute
from registry.store import _identifier


ROOT = Path(__file__).resolve().parent.parent


def feature_parquet(data, features) -> bytes:
    frame = data.loc[:, ["date", "numerai_ticker"] + features].copy(deep=False)
    frame.attrs = {}
    return frame.to_parquet(index=False)


def run(registry, trial_id, query_id, image_id, directory, data, candidate, baseline, features, missing_features, runtime):
    """正解列を渡さず推論し、予測と実行証拠を返す。実 Holdout の隔離証明ではない。"""
    _identifier(trial_id, "trial_id")
    _identifier(query_id, "query_id")
    keys = ["date", "numerai_ticker"]
    if (not isinstance(data, pd.DataFrame) or data.empty or not data.columns.is_unique
            or not isinstance(features, list) or not features
            or any(not isinstance(name, str) or not name.startswith("feature_") for name in features)
            or len(features) != len(set(features)) or set(data.columns) != set(keys + features)):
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
    root.mkdir(parents=False, exist_ok=True)
    inputs, outputs = root / "input", root / "output"
    if (root.is_symlink() or not root.is_dir()
            or getattr(root.lstat(), "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)):
        raise ValueError("inference directory is not a normal directory")
    if {path.name for path in root.iterdir()} - {"input", "output"}:
        raise ValueError("inference directory contains unexpected files")
    for directory_path in (inputs, outputs):
        directory_path.mkdir(exist_ok=True)
        info = directory_path.lstat()
        if (directory_path.is_symlink() or not directory_path.is_dir()
                or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)):
            raise ValueError("inference subdirectory is not a normal directory")
    contents = {"features.parquet": feature_parquet(data, features), "candidate.txt": candidate, "baseline.txt": baseline,
                "worker.py": (ROOT / "orchestrator/holdout_inference_worker.py").read_bytes(),
                "predict.py": (ROOT / "deployment/predict.py").read_bytes(),
                "settings.json": json.dumps({"features": features, "missing_features": missing_features,
                                             "runtime": runtime}, sort_keys=True, separators=(",", ":")).encode()}
    if {path.name for path in inputs.iterdir()} - set(contents):
        raise ValueError("inference input contains unexpected files")
    output_names = {path.name for path in outputs.iterdir()}
    if output_names - {"predictions.parquet"}:
        raise ValueError("inference output contains unexpected files")
    attempt_id = "holdout-inference:" + query_id
    try:
        previous = registry.get_attempt(attempt_id)
    except ValueError:
        previous = None
    if output_names and (previous is None or previous["status"] != "succeeded"):
        raise ValueError("inference output exists before a successful attempt")
    for name, content in contents.items():
        path = inputs / name
        if path.exists() or path.is_symlink():
            info = path.lstat()
            if (path.is_symlink() or not path.is_file() or info.st_nlink != 1
                    or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
                    or path.read_bytes() != content):
                raise ValueError("existing inference input differs")
        else:
            with path.open("xb") as stream:
                stream.write(content)
    name = "numerai-holdout-" + hashlib.sha256((str(root) + "\0" + query_id).encode()).hexdigest()[:24]
    registry.reserve_attempt(attempt_id, attempt_id, trial_id, "holdout-inference", name)
    result = execute(registry, attempt_id, image_id, inputs, outputs, ["python", "/input/worker.py"],
                     1, 2048, 90, enforce_deadline=True, trusted_image_ids=[image_id])
    if result["exit_code"] != 0 or result["timed_out"]:
        raise RuntimeError("feature-only inference failed")
    path = outputs / "predictions.parquet"
    if (path.is_symlink() or not path.is_file() or path.lstat().st_nlink != 1
            or getattr(path.lstat(), "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
            or {item.name for item in outputs.iterdir()} != {path.name}):
        raise ValueError("inference output is missing or unexpected")
    payload = path.read_bytes()
    predictions = pd.read_parquet(BytesIO(payload))
    if predictions.columns.tolist() != keys + ["candidate", "baseline"]:
        raise ValueError("invalid prediction columns")
    return predictions, {"attempt_id": attempt_id, "job_name": name, "runner": result,
                         "input_sha256": {name: hashlib.sha256(content).hexdigest() for name, content in contents.items()},
                         "predictions_sha256": hashlib.sha256(payload).hexdigest()}
