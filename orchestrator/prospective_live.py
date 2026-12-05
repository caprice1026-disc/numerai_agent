"""公開ラウンドの受付中に、固定済みモデルの予測をローカルに保存する。"""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
from io import BytesIO
import json
from pathlib import Path
import sqlite3
import uuid

from numerapi import NumerAPI
import numpy as np
import pandas as pd
from pyarrow.parquet import ParquetFile

from deployment.provenance import CandidatePackages
from evaluation.candidate import inference_spec
from monitoring.live import _timestamp
from orchestrator.container_runner import execute
from orchestrator.real_candidate_package_probe import INFERENCE_IMAGE, _bytes, _hash, _regular, _write_inputs
from registry.store import Registry, _json


DATASET = "v6.0/live.parquet"
TRIAL = "prospective-live"
ARTIFACTS = {"snapshot": "live.parquet", "features": "input/live.parquet", "benchmark-keys": "input/benchmark.parquet",
             "package": "input/predict.pkl", "predictions": "predictions.csv", "receipt": "receipt.json"}
KEYS = ["numerai_ticker", "date"]


@contextmanager
def _read_registry(path):
    if not _regular(path):
        raise ValueError("registry is not a regular file")
    registry = Registry.__new__(Registry)
    registry.connection = sqlite3.connect(path.resolve(strict=True).as_uri() + "?mode=ro", uri=True, isolation_level=None)
    try:
        registry.connection.execute("BEGIN")
        yield registry
    finally:
        registry.close()


def _check_window(round_info, when):
    opened, closed, score, resolved = (_timestamp(round_info[key]) for key in
                                       ("openTime", "closeTime", "scoreTime", "resolveTime"))
    if not opened <= _timestamp(when) < min(closed, score) or not max(closed, score) <= resolved:
        raise ValueError("round is outside its prediction capture window")


def _public_round(api, number):
    if type(number) is not int or number <= 0:
        raise ValueError("round must be a positive integer")
    rows = api.list_rounds(number=number, limit=2)
    if len(rows) != 1 or rows[0].get("number") != number:
        raise ValueError("expected exactly one matching public round")
    row = rows[0]
    if (row.get("resolvedGeneral") is not False or not isinstance(row.get("id"), str) or not row["id"]
            or not isinstance(row.get("target"), str) or not row["target"].startswith("target_")
            or type(row.get("dataDatestamp")) is not int):
        raise ValueError("round identity, target or resolution is invalid")
    result = {key: row[key] for key in ("number", "id", "resolvedGeneral", "target")}
    result["date"] = datetime.strptime(str(row["dataDatestamp"]), "%Y%m%d").date().isoformat()
    result.update({key: _timestamp(row.get(key)).isoformat() for key in ("openTime", "closeTime", "scoreTime", "resolveTime")})
    _check_window(result, datetime.now(timezone.utc))
    return result


def _live_features(payload, round_info, features):
    parquet = ParquetFile(BytesIO(payload))
    names = parquet.schema_arrow.names
    targets = [name for name in names if name == "target" or name.startswith("target_")]
    required = set(KEYS + features + ["data_type", round_info["target"]])
    if len(names) != len(set(names)) or not required.issubset(names):
        raise ValueError("snapshot has ambiguous columns or is missing required fields")
    labels = parquet.read(columns=targets)
    if any(column.null_count != len(labels) for column in labels.columns):
        raise ValueError("live snapshot contains a non-null target")
    live = parquet.read(columns=KEYS + features + ["data_type"]).to_pandas()
    if (len(live) != len(labels) or live.empty or not live["data_type"].eq("live").fillna(False).all()
            or live["numerai_ticker"].duplicated().any()
            or not live["numerai_ticker"].map(lambda value: isinstance(value, str) and bool(value.strip())).all()):
        raise ValueError("snapshot has invalid live rows or ticker keys")
    _check_dates(live, round_info["date"])
    return live[KEYS + features]


def _check_dates(frame, expected):
    if pd.api.types.is_numeric_dtype(frame["date"]):
        raise ValueError("numeric row dates are invalid")
    dates = pd.to_datetime(frame["date"], errors="raise", utc=True)
    if dates.isna().any() or not dates.eq(dates.dt.normalize()).all() or set(dates.dt.strftime("%Y-%m-%d")) != {expected}:
        raise ValueError("row date differs from the public round date")


def _check_predictions(payload, live, round_info):
    prediction = pd.read_csv(BytesIO(payload), dtype={"numerai_ticker": str}, keep_default_na=False)
    if (set(prediction.columns) != {*KEYS, "prediction"} or prediction.columns.size != 3
            or len(prediction) != len(live) or prediction["numerai_ticker"].duplicated().any()
            or set(prediction["numerai_ticker"]) != set(live["numerai_ticker"])):
        raise ValueError("prediction keys do not match the live snapshot")
    _check_dates(prediction, round_info["date"])
    values = prediction["prediction"]
    if (not pd.api.types.is_numeric_dtype(values) or pd.api.types.is_bool_dtype(values)
            or not np.isfinite(values).all() or not values.between(0, 1, inclusive="right").all()):
        raise ValueError("invalid prediction values")


def _verify_package(candidate_directory, candidate_id, digest):
    with _read_registry(Path(candidate_directory) / "registry.sqlite") as registry:
        packages = CandidatePackages(registry)
        key = (candidate_id, digest)
        origin = registry.connection.execute(
            "SELECT origin FROM candidate_package_origins WHERE candidate_id=? AND sha256=?", key).fetchone()
        if origin != ("probe",):
            raise ValueError("expected a package from the existing verified Docker build")
        packages.verify(candidate_id, digest, registry)
        artifact_id, = registry.connection.execute(
            "SELECT artifact_id FROM candidate_packages WHERE candidate_id=? AND sha256=?", key).fetchone()
        content = Path(registry.get_artifact(artifact_id)["path"]).read_bytes()
        if _hash(content) != digest:
            raise ValueError("verified package changed while reading")
        features, _ = inference_spec(packages.candidates.read(candidate_id), check_runtime=False)
        return content, features["features"]


def run(api, round_number, candidate_directory, candidate_id, package_sha256, directory):
    round_info = _public_round(api, round_number)
    package, features = _verify_package(candidate_directory, candidate_id, package_sha256)
    root = Path(directory).absolute()
    root.mkdir(exist_ok=False)
    root = root.resolve(strict=True)
    snapshot_path = root / ARTIFACTS["snapshot"]
    definition = {"version": 1, "dataset": DATASET, "round": round_info, "candidate_id": candidate_id,
                  "package_sha256": package_sha256, "features": features, "image": INFERENCE_IMAGE,
                  "controller_sha256": _hash(Path(__file__).read_bytes())}
    registry = Registry(root / "registry.sqlite")
    try:
        registry.register_trial(TRIAL, definition)
        registry.transition(TRIAL, "capture-start", "running", {})
        api.download_dataset(DATASET, dest_path=str(snapshot_path), round_num=round_number)
        snapshot = snapshot_path.read_bytes()
        live = _live_features(snapshot, round_info, features)
        _check_window(round_info, datetime.now(timezone.utc))
        inputs, outputs = root / "input", root / "output"
        _write_inputs(inputs, {"live.parquet": _bytes(live), "benchmark.parquet": _bytes(live[KEYS]),
                               "predict.pkl": package})
        outputs.mkdir()
        registry.reserve_attempt("inference", "inference", TRIAL, "inference", "numerai-local-" + uuid.uuid4().hex)
        job = execute(registry, "inference", INFERENCE_IMAGE, inputs, outputs,
                      ["--model", "/input/predict.pkl", "--dataset", "/input/live.parquet",
                       "--benchmarks", "/input/benchmark.parquet", "--output_dir", "/output"],
                      1, 4096, 120, trusted_image_ids=[INFERENCE_IMAGE])
        files = list(outputs.iterdir())
        if (job.get("exit_code") != 0 or job.get("timed_out") or len(files) != 1
                or not files[0].match("live_predictions-*.csv") or not _regular(files[0])):
            raise ValueError("Docker inference did not produce one prediction file")
        predictions = files[0].read_bytes()
        _check_predictions(predictions, live, round_info)
        if _public_round(api, round_number) != round_info:
            raise ValueError("round metadata changed during prediction capture")
        with (root / ARTIFACTS["predictions"]).open("xb") as stream:
            stream.write(predictions)
        frozen_at = datetime.now(timezone.utc)
        _check_window(round_info, frozen_at)
        hashes = {name: _hash((root / relative).read_bytes()) for name, relative in ARTIFACTS.items() if name != "receipt"}
        if (hashes["snapshot"] != _hash(snapshot) or hashes["package"] != package_sha256
                or hashes["predictions"] != _hash(predictions)):
            raise ValueError("capture input or output changed before registration")
        receipt = {"definition": definition, "job": job, "rows": len(live), "sha256": hashes,
                   "frozen_at": frozen_at.isoformat(), "timestamp_source": "local UTC clock",
                   "purpose": "local prospective observation"}
        with (root / ARTIFACTS["receipt"]).open("xb") as stream:
            stream.write((_json(receipt) + "\n").encode())
        for name, relative in ARTIFACTS.items():
            registry.register_artifact(name, TRIAL, name, root / relative, "research")
            if name != "receipt" and registry.get_artifact(name)["sha256"] != hashes[name]:
                raise ValueError("capture artifact changed during registration")
        registry.transition(TRIAL, "capture-complete", "succeeded", {"receipt": registry.get_artifact("receipt")["sha256"]})
    except (Exception, KeyboardInterrupt):
        if registry.get_trial(TRIAL)["state"] == "running":
            registry.transition(TRIAL, "capture-incomplete", "interrupted", {})
        raise
    finally:
        registry.close()
    return verify(root)


def verify(directory, expected_receipt_sha256=None):
    root = Path(directory).resolve(strict=True)
    with _read_registry(root / "registry.sqlite") as registry:
        trial, attempt = registry.get_trial(TRIAL), registry.get_attempt("inference")
        if (trial["state"] != "succeeded" or attempt["status"] != "succeeded"
                or attempt["trial_id"] != TRIAL or attempt["stage"] != "inference"
                or attempt["result"].get("exit_code") != 0 or attempt["result"].get("timed_out")):
            raise ValueError("capture or inference was not completed")
        payloads, hashes = {}, {}
        for name, relative in ARTIFACTS.items():
            path = root / relative
            artifact = registry.get_artifact(name)
            if not _regular(path) or artifact["trial_id"] != TRIAL or artifact["kind"] != name or artifact["visibility"] != "research":
                raise ValueError(f"invalid {name} artifact")
            payloads[name] = path.read_bytes()
            hashes[name] = _hash(payloads[name])
            if hashes[name] != artifact["sha256"] or len(payloads[name]) != artifact["size_bytes"]:
                raise ValueError(f"{name} artifact hash or size differs")
        receipt_sha = hashes.pop("receipt")
        if expected_receipt_sha256 is not None and expected_receipt_sha256 != receipt_sha:
            raise ValueError("receipt does not match the expected SHA-256")
        complete = registry.connection.execute(
            "SELECT details FROM events WHERE event_key=? AND trial_id=? AND new_state=?",
            ("capture-complete", TRIAL, "succeeded")).fetchone()
        if complete is None or json.loads(complete[0]) != {"receipt": receipt_sha}:
            raise ValueError("receipt differs from the completed trial event")
        receipt = json.loads(payloads["receipt"])
        definition = trial["definition"]
        if (receipt["definition"] != definition or receipt["job"] != attempt["result"] or receipt["sha256"] != hashes
                or hashes["package"] != definition["package_sha256"]
                or receipt["timestamp_source"] != "local UTC clock"):
            raise ValueError("receipt differs from registered capture")
        _check_window(definition["round"], receipt["frozen_at"])
        if not _timestamp(trial["created_at"]) <= _timestamp(attempt["ended_at"]) <= _timestamp(receipt["frozen_at"]):
            raise ValueError("capture times are inconsistent")
        live = _live_features(payloads["snapshot"], definition["round"], definition["features"])
        pd.testing.assert_frame_equal(pd.read_parquet(BytesIO(payloads["features"])), live.reset_index(drop=True))
        pd.testing.assert_frame_equal(pd.read_parquet(BytesIO(payloads["benchmark-keys"])), live[KEYS].reset_index(drop=True))
        _check_predictions(payloads["predictions"], live, definition["round"])
        if receipt["rows"] != len(live):
            raise ValueError("receipt row count differs")
        return {"round": definition["round"]["number"], "rows": len(live), "frozen_at": receipt["frozen_at"],
                "receipt_sha256": receipt_sha, "snapshot_sha256": hashes["snapshot"], "predictions_sha256": hashes["predictions"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    capture = actions.add_parser("run")
    capture.add_argument("round", type=int)
    capture.add_argument("candidate_directory")
    capture.add_argument("candidate_id")
    capture.add_argument("package_sha256")
    capture.add_argument("directory")
    verification = actions.add_parser("verify")
    verification.add_argument("directory")
    verification.add_argument("--receipt-sha256")
    args = parser.parse_args()
    if args.action == "run":
        result = run(NumerAPI(show_progress_bars=False), args.round, args.candidate_directory,
                     args.candidate_id, args.package_sha256, args.directory)
    else:
        result = verify(args.directory, args.receipt_sha256)
    print(_json(result))


if __name__ == "__main__":
    main()
