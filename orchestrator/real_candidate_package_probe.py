"""固定済み実データ候補を隔離環境でパッケージ化し、過去 live 入力で動作確認する。"""

import argparse
import hashlib
from io import BytesIO
import json
from pathlib import Path
import stat

import pandas as pd

from evaluation.candidate import inference_spec
from evaluation.holdout import freeze_candidate
from orchestrator.budget import Budget
from orchestrator.container_runner import execute
from orchestrator.freeze_real_candidate import ROOT, freeze
from orchestrator.real_live_probe import LIVE_SHA, validate_predictions
from registry.store import Registry


TRAINING_IMAGE = "sha256:2800bce042b00ae15272b321529d45b3c3ab12ebd16bdcca8c90da58fac6a057"
INFERENCE_IMAGE = "sha256:cd0a387d41f255ac72ade636c3eef2989d53db45ee1f31b1dc319ea6ccf97eab"
OLD_PREDICTIONS_SHA = "e698c3b7330b1c2e4016c7229a3759ee3fea52b8bbbdbab6582d5b18aca72af5"
WORKER = r'''import hashlib, json, sys
from pathlib import Path
sys.path.insert(0, "/input")
from evaluation.candidate import inference_spec
from evaluation.holdout import COMPONENTS, freeze_candidate
from deployment.package import _package_bytes

root = Path("/input")
components = {name: (root / "components" / name).read_bytes() for name in COMPONENTS}
candidate_id = freeze_candidate({name: hashlib.sha256(value).hexdigest() for name, value in components.items()})
expected = json.loads((root / "settings.json").read_text(encoding="utf-8"))["candidate_id"]
if candidate_id != expected:
    raise ValueError("candidate hash mismatch")
features, runtime = inference_spec(components)
result = _package_bytes(components["model"], hashlib.sha256(components["model"]).hexdigest(),
                        features["features"], features["missing_features"], "/output/candidate.pkl", runtime)
result["candidate_id"] = candidate_id
Path("/output/package.json").write_text(json.dumps(result, sort_keys=True), encoding="utf-8")
'''


def _hash(value):
    return hashlib.sha256(value).hexdigest()


def _bytes(frame):
    buffer = BytesIO()
    frame.to_parquet(buffer, index=False)
    return buffer.getvalue()


def _regular(path):
    if path.is_symlink() or not path.is_file():
        return False
    info = path.lstat()
    return info.st_nlink == 1 and not (getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _validate_package_report(report, candidate_id, payload, model, features, runtime):
    if (not isinstance(report, dict) or report.get("candidate_id") != candidate_id
            or report.get("package_sha256") != _hash(payload) or report.get("model_sha256") != _hash(model)
            or report.get("features") != features["features"]
            or report.get("missing_features") != features["missing_features"] or report.get("runtime") != runtime):
        raise ValueError("candidate package report mismatch")


def _write_inputs(directory, files):
    directory.mkdir()
    for name, content in files.items():
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(content)


def run(source_directory, candidate_directory, output_directory):
    fixed = freeze(source_directory, candidate_directory)
    candidate_root = Path(candidate_directory).resolve(strict=True)
    components = {path.name: path.read_bytes() for path in (candidate_root / "components").iterdir()}
    candidate_id = freeze_candidate({name: _hash(content) for name, content in components.items()})
    if candidate_id != fixed["candidate_id"]:
        raise ValueError("candidate files changed after verification")
    features, runtime = inference_spec(components, check_runtime=False)
    snapshot = ROOT / "data/metadata/live-round-1413.parquet"
    if _hash(snapshot.read_bytes()) != LIVE_SHA:
        raise ValueError("live snapshot hash mismatch")
    live = pd.read_parquet(snapshot, columns=["date", "numerai_ticker", *features["features"]])
    if _hash(snapshot.read_bytes()) != LIVE_SHA:
        raise ValueError("live snapshot changed while reading")
    previous = ROOT / "runs/real-live-1413-20261205-v3/artifacts" / OLD_PREDICTIONS_SHA
    if _hash(previous.read_bytes()) != OLD_PREDICTIONS_SHA:
        raise ValueError("previous predictions hash mismatch")

    root = Path(output_directory).absolute()
    root.mkdir(parents=False, exist_ok=False)
    package_input, package_output = root / "package-input", root / "package-output"
    inference_input, inference_output = root / "inference-input", root / "inference-output"
    files = {"worker.py": WORKER.encode(), "settings.json": json.dumps({"candidate_id": candidate_id}, sort_keys=True).encode(),
             **{"components/" + name: content for name, content in components.items()}}
    for name in ("deployment/__init__.py", "deployment/package.py", "deployment/predict.py", "evaluation/__init__.py",
                 "evaluation/candidate.py", "evaluation/holdout.py", "registry/__init__.py", "registry/store.py"):
        files[name] = (ROOT / name).read_bytes()
    _write_inputs(package_input, files)
    package_output.mkdir()
    inference_output.mkdir()
    registry = Registry(root / "registry.sqlite")
    try:
        budget = Budget(registry)
        budget.configure("package-probe", {"jobs": 2, "wall_seconds": 240})
        registry.register_trial("package-probe", {"candidate_id": candidate_id, "live_sha256": LIVE_SHA,
                                "training_image": TRAINING_IMAGE, "inference_image": INFERENCE_IMAGE,
                                "controller_sha256": _hash(Path(__file__).read_bytes()),
                                "qualification": "technical verification only; not a submission or promotion"})
        budget.reserve("package-probe", "package-budget", {"jobs": 2, "wall_seconds": 240})
        registry.transition("package-probe", "start", "running", {})
        suffix = _hash(str(root).encode())[:20]
        registry.reserve_attempt("package", "package", "package-probe", "package", "numerai-candidate-package-" + suffix)
        job = execute(registry, "package", TRAINING_IMAGE, package_input, package_output,
                      ["python", "/input/worker.py"], 1, 4096, 120, trusted_image_ids=[TRAINING_IMAGE])
        if job["exit_code"] != 0 or job["timed_out"]:
            raise RuntimeError("candidate packaging failed")
        package_file, report_file = package_output / "candidate.pkl", package_output / "package.json"
        if ({path.name for path in package_output.iterdir()} != {package_file.name, report_file.name}
                or not _regular(package_file) or not _regular(report_file)):
            raise ValueError("candidate package output is missing or unexpected")
        payload = package_file.read_bytes()
        package_report = json.loads(report_file.read_text(encoding="utf-8"))
        _validate_package_report(package_report, candidate_id, payload, components["model"], features, runtime)
        _write_inputs(inference_input, {"predict.pkl": payload, "live.parquet": _bytes(live),
                                       "benchmark.parquet": _bytes(live[["numerai_ticker", "date"]])})
        registry.reserve_attempt("inference", "inference", "package-probe", "inference", "numerai-candidate-predict-" + suffix)
        job = execute(registry, "inference", INFERENCE_IMAGE, inference_input, inference_output,
                      ["--model", "/input/predict.pkl", "--dataset", "/input/live.parquet",
                       "--benchmarks", "/input/benchmark.parquet", "--output_dir", "/output"],
                      1, 4096, 120, trusted_image_ids=[INFERENCE_IMAGE])
        if job["exit_code"] != 0 or job["timed_out"]:
            raise RuntimeError("official inference failed")
        files = list(inference_output.glob("live_predictions-*.csv"))
        if (len(files) != 1 or not _regular(files[0])
                or {path.name for path in inference_output.iterdir()} != {files[0].name}):
            raise ValueError("official prediction output is missing or ambiguous")
        predictions = pd.read_csv(files[0])
        validate_predictions(live, predictions, pd.read_csv(previous))
        for artifact_id, kind, path in (("package", "package", package_output / "candidate.pkl"),
                                        ("predictions", "predictions", files[0]),
                                        ("package-report", "report", package_output / "package.json")):
            registry.register_artifact(artifact_id, "package-probe", kind, path, "research")
        budget.settle("package-budget", {"jobs": 2, "wall_seconds": None})
        registry.transition("package-probe", "complete", "succeeded", {})
        return {"candidate_id": candidate_id, "package_sha256": _hash(payload), "rows": len(predictions),
                "predictions_sha256": _hash(files[0].read_bytes()),
                "qualification": "technical verification only; not a submission or promotion"}
    finally:
        registry.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_directory")
    parser.add_argument("candidate_directory")
    parser.add_argument("output_directory")
    args = parser.parse_args()
    print(json.dumps(run(args.source_directory, args.candidate_directory, args.output_directory), ensure_ascii=False))


if __name__ == "__main__":
    main()
