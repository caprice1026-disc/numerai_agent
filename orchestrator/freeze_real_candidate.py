"""実データ技術試験のモデルを再学習せず評価候補として固定する。"""

import argparse
import hashlib
import json
from pathlib import Path
import sqlite3
import stat

import lightgbm as lgb
import pandas as pd
import pyarrow.parquet as parquet

from contracts.dataset import load_snapshot
from deployment import package, predict
from evaluation.candidate import CandidateFiles, inference_spec
from evaluation.holdout import HoldoutLedger
from orchestrator.container_runner import execute
from orchestrator.real_live_probe import META_SHA, TRAIN_SHA
from registry.store import Registry, _json


ROOT = Path(__file__).resolve().parent.parent
SOURCE_TRIAL = "live-1413-baseline-probe"
MODEL_SHA = "40857dd77a7aaed9762df359f691cf3fab3b99ffa02142271ae0560407c4582d"
REPORT_SHA = "947c4d0c21dd7b0d15f67277d74bf0e944fb202a05a5c93a28f33e1c490f6a0d"
SOURCE_CODE_SHA = "955501dc4cd2145931a86fda47dc9938c9905e6c33b82e3aabdc6720a10dfa14"


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _read(path, digest):
    content = Path(path).read_bytes()
    if _hash(content) != digest:
        raise ValueError("source artifact hash mismatch")
    return content


def _put(path, content):
    if path.exists() or path.is_symlink():
        info = path.lstat()
        if (path.is_symlink() or not path.is_file() or info.st_nlink != 1
                or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
                or path.read_bytes() != content):
            raise ValueError("existing candidate file differs")
    else:
        with path.open("xb") as stream:
            stream.write(content)


def freeze(source_directory, output_directory):
    source = Path(source_directory).resolve(strict=True)
    train_path = ROOT / "data/metadata/train-row-group-0.parquet"
    meta_path = ROOT / "data/metadata/features.json"
    metadata = json.loads(_read(meta_path, META_SHA))
    _read(train_path, TRAIN_SHA)
    source_database = source / "registry.sqlite"
    if source_database.is_symlink() or not source_database.is_file():
        raise ValueError("source registry is unavailable")
    source_registry = Registry.__new__(Registry)
    source_registry.connection = sqlite3.connect(source_database.resolve().as_uri() + "?mode=ro", uri=True,
                                                 timeout=30, isolation_level=None)
    try:
        source_registry.connection.execute("BEGIN")
        trial = source_registry.get_trial(SOURCE_TRIAL)
        definition = trial["definition"]
        if (trial["state"] != "succeeded" or definition.get("train_sha256") != TRAIN_SHA
                or definition.get("features_sha256") != META_SHA or definition.get("code_sha256") != SOURCE_CODE_SHA):
            raise ValueError("source trial is not the expected completed run")
        for artifact_id in ("live-model", "live-training-report"):
            if not source_registry.verify_artifact(artifact_id):
                raise ValueError("source artifact is missing or changed")
        model_artifact = source_registry.get_artifact("live-model")
        if model_artifact["sha256"] != MODEL_SHA:
            raise ValueError("source model does not match the expected baseline")
        model_bytes = _read(model_artifact["path"], MODEL_SHA)
        report_artifact = source_registry.get_artifact("live-training-report")
        if report_artifact["sha256"] != REPORT_SHA:
            raise ValueError("source training report does not match")
        report = json.loads(_read(report_artifact["path"], REPORT_SHA))
        info = report["package"]
        if (info["model_sha256"] != MODEL_SHA or info["missing_features"] != []
                or info["runtime"] != {"python": "3.13", "lightgbm": "4.5.0", "cloudpickle": "3.1.2"}):
            raise ValueError("source package report does not match model")
        expected_features = [name for name in parquet.read_schema(train_path).names if name in metadata["feature_sets"]["small"]]
        if (len(expected_features) != 100 or info["features"] != expected_features
                or set(metadata["feature_sets"]["small"]) - set(expected_features) != {"feature_country"}):
            raise ValueError("source feature metadata or order does not match")
        model = lgb.Booster(model_str=model_bytes.decode("utf-8"))
        if model.feature_name() != expected_features:
            raise ValueError("source model feature order does not match")
        expected = load_snapshot(train_path, TRAIN_SHA, expected_features, "target_jupiter_60", [])
        expected = expected[["date", "numerai_ticker", *expected_features, "target_jupiter_60"]]
        actual = pd.read_parquet(source / "train-input/training.parquet")
        try:
            pd.testing.assert_frame_equal(actual, expected, check_exact=True)
        except AssertionError as exc:
            raise ValueError("saved training input does not match the frozen snapshot") from exc
        if source_registry.get_attempt("live-train")["status"] != "succeeded":
            raise ValueError("source training job is not already complete")
        result = execute(source_registry, "live-train", definition["training_image"], source / "train-input",
                         source / "train-output", ["python", "/input/worker.py"], 1, 4096, 120,
                         trusted_image_ids=[definition["training_image"]])
        if (result["exit_code"] != 0 or result["timed_out"]
                or result["spec_sha256"] != "d214f76e269a2320e99adca19d16498f61037f9b986cb63c50340e367e391506"
                or _hash((source / "train-output/model.txt").read_bytes()) != MODEL_SHA):
            raise ValueError("source training execution or output is inconsistent")
        components = {"model": model_bytes, "inference_code": Path(predict.__file__).read_bytes(),
                      "features": json.dumps({"features": expected_features, "missing_features": []}, sort_keys=True).encode(),
                      "dependencies": json.dumps({**info["runtime"], "package_sha256": _hash(Path(package.__file__).read_bytes())},
                                                 sort_keys=True).encode(),
                      **{name: b'{"mode":"none"}' for name in ("preprocessing", "neutralization", "ensemble")}}
        inference_spec(components, check_runtime=False)
        provenance = {"kind": "real-baseline-freeze", "source_trial": SOURCE_TRIAL, "source_trial_definition": definition,
                      "training_input_sha256": _hash((source / "train-input/training.parquet").read_bytes()),
                      "source_model_sha256": MODEL_SHA, "source_report_sha256": report_artifact["sha256"],
                      "source_job": result, "target": "target_jupiter_60", "feature_count": len(expected_features),
                      "qualification": "technical baseline only; no independent holdout or performance claim"}
    finally:
        source_registry.close()

    root = Path(output_directory).absolute()
    root.mkdir(parents=False, exist_ok=True)
    if (root.is_symlink() or not root.is_dir()
            or getattr(root.lstat(), "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)):
        raise ValueError("candidate output is not a normal directory")
    existing_names = {path.name for path in root.iterdir()}
    if existing_names - {"registry.sqlite", "components", "provenance.json"}:
        raise ValueError("candidate output contains unexpected files")
    marker = root / "provenance.json"
    if existing_names and not marker.is_file():
        raise ValueError("existing candidate output has no provenance marker")
    _put(marker, _json(provenance).encode("utf-8"))
    database = root / "registry.sqlite"
    if database.exists() or database.is_symlink():
        info = database.lstat()
        if (database.is_symlink() or not database.is_file() or info.st_nlink != 1
                or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)):
            raise ValueError("candidate registry is not a normal file")
        try:
            connection = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
            try:
                row = connection.execute("SELECT definition FROM trials WHERE trial_id = ?", ("real-baseline",)).fetchone()
            finally:
                connection.close()
        except sqlite3.Error as exc:
            raise ValueError("existing candidate registry cannot be verified") from exc
        if row is None or row[0] != _json(provenance):
            raise ValueError("existing candidate registry has a different trial")
    directory = root / "components"
    directory.mkdir(exist_ok=True)
    if (directory.is_symlink() or not directory.is_dir()
            or getattr(directory.lstat(), "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)):
        raise ValueError("candidate component directory is not normal")
    if {path.name for path in directory.iterdir()} - set(components):
        raise ValueError("candidate components contain unexpected files")
    for name, content in components.items():
        _put(directory / name, content)
    registry = Registry(database)
    try:
        registry.register_trial("real-baseline", provenance)
        HoldoutLedger(registry)
        for name in components:
            registry.register_artifact(name, "real-baseline", name, directory / name, "research")
        candidate = CandidateFiles(registry)
        candidate_id = candidate.register({name: name for name in components})
        if candidate.read(candidate_id) != components:
            raise ValueError("frozen candidate verification failed")
        return {"candidate_id": candidate_id, "model_sha256": MODEL_SHA, "training_snapshot_sha256": TRAIN_SHA,
                "feature_count": len(expected_features), "qualification": provenance["qualification"]}
    finally:
        registry.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_directory")
    parser.add_argument("output_directory")
    args = parser.parse_args()
    print(json.dumps(freeze(args.source_directory, args.output_directory), ensure_ascii=False))


if __name__ == "__main__":
    main()
