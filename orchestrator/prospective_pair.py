"""保存した公開特徴量で、受付中にモデル2組の予測を固定する。"""

import argparse
from contextlib import closing
from datetime import datetime, timezone
from io import BytesIO
import json
from pathlib import Path
import re

import pandas as pd
import requests

from evaluation.scorer import KEYS, _prepare
from monitoring.live import _timestamp
from orchestrator import holdout_inference, prospective_live
from orchestrator.prospective_corr import _checked_bytes
from orchestrator.prospective_pair_score import PREDICTIONS, scoring_spec
from orchestrator.prospective_research_models import verified_models
from orchestrator.real_candidate_package_probe import TRAINING_IMAGE, _hash
from registry.store import Registry, _json


TRIAL = "prospective-pair"
RUNTIME = {"python": "3.13", "lightgbm": "4.5.0", "cloudpickle": "3.1.2"}
RECEIPT = "receipt.json"
FEATURES = "inference/input/features.parquet"


class PublicRounds:
    def list_rounds(self, *, number, limit):
        query = """query($number: Int!, $limit: Int!) {
            rounds(tournament: 8, number: $number, limit: $limit) {
                id number target openTime closeTime scoreTime resolveTime resolvedGeneral dataDatestamp
            }
        }"""
        body = {"query": query, "variables": {"number": number, "limit": limit}}
        with requests.post("https://api-tournament.numer.ai/", json=body, headers={"Accept": "application/json"},
                           auth=lambda request: request, timeout=15, allow_redirects=False, stream=True) as result:
            result.raise_for_status()
            content = result.raw.read(65537, decode_content=True)
        if len(content) > 65536:
            raise ValueError("public round metadata exceeds its size limit")
        payload = json.loads(content)
        data = payload.get("data") if isinstance(payload, dict) and not payload.get("errors") else None
        rows = data.get("rounds") if isinstance(data, dict) else None
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError("public round metadata is unavailable")
        return rows


def _require_hash(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError("an independent receipt SHA-256 is required")


def _check_predictions(predictions, live, round_info):
    if predictions.columns.tolist() != KEYS + ["candidate", "baseline"]:
        raise ValueError("unexpected paired prediction columns")
    prospective_live._check_dates(live, round_info["date"])
    keys = _prepare(live[KEYS].assign(present=1), "present").index
    for name in ("candidate", "baseline"):
        values = _prepare(predictions, name)
        if not values.index.equals(keys):
            raise ValueError("paired prediction keys do not match the live snapshot")
        if values[name].nunique() < 2 or not values[name].between(0, 1, inclusive="right").all():
            raise ValueError("paired predictions must contain valid non-constant ranks")
    return _hash(_json([[day.date().isoformat(), ticker] for day, ticker in keys]).encode("utf-8"))


def capture(api, capture_directory, receipt_sha256, comparison_directory, output_directory):
    _require_hash(receipt_sha256)
    archived = prospective_live.verify(capture_directory, expected_receipt_sha256=receipt_sha256)
    source = Path(capture_directory).resolve(strict=True)
    original = json.loads(_checked_bytes(source / prospective_live.ARTIFACTS["receipt"], receipt_sha256))
    round_info = prospective_live._public_round(api, archived["round"])
    if round_info != original["definition"]["round"]:
        raise ValueError("public round differs from the archived live snapshot")
    models = verified_models(comparison_directory, TRAINING_IMAGE)
    if models["provenance"]["target"] != round_info["target"]:
        raise ValueError("paired model training target differs from the public round")
    feature_path = source / prospective_live.ARTIFACTS["features"]
    feature_sha256 = original["sha256"]["features"]
    live = pd.read_parquet(BytesIO(_checked_bytes(feature_path, feature_sha256)))
    if len(live) != archived["rows"] or not set(KEYS + models["features"]).issubset(live.columns):
        raise ValueError("the archived snapshot does not cover the paired models' inputs")
    scoring = scoring_spec()
    model_hashes = {name: _hash(models[name]) for name in ("candidate", "baseline")}
    definition = {"version": 1, "round": round_info, "source_receipt_sha256": receipt_sha256,
                  "source_snapshot_sha256": archived["snapshot_sha256"], "source_feature_sha256": feature_sha256,
                  "model_sha256": model_hashes, "model_provenance": models["provenance"],
                  "inference_image": TRAINING_IMAGE, "inference_runtime": RUNTIME, "scoring": scoring,
                  "controller_sha256": _hash(Path(__file__).read_bytes())}
    root = Path(output_directory).absolute()
    root.mkdir(exist_ok=False)
    root = root.resolve(strict=True)
    with closing(Registry(root / "registry.sqlite")) as registry:
        registry.register_trial(TRIAL, definition)
        registry.transition(TRIAL, "pair-start", "running", {})
        try:
            predictions, inference = holdout_inference.run(registry, TRIAL, TRIAL, TRAINING_IMAGE, root / "inference",
                                                            live, models["candidate"], models["baseline"],
                                                            models["features"], [], RUNTIME)
            coverage = _check_predictions(predictions, live, round_info)
            if prospective_live._public_round(api, archived["round"]) != round_info:
                raise ValueError("round metadata changed during paired capture")
            frozen_at = datetime.now(timezone.utc).isoformat()
            prospective_live._check_window(round_info, frozen_at)
            receipt = {"definition": definition, "round": round_info, "scoring": scoring, "rows": len(predictions),
                       "coverage_sha256": coverage, "predictions_sha256": inference["predictions_sha256"],
                       "inference": inference, "frozen_at": frozen_at, "timestamp_source": "local UTC clock"}
            encoded = (_json(receipt) + "\n").encode("utf-8")
            expected = _hash(encoded)
            with (root / RECEIPT).open("xb") as stream:
                stream.write(encoded)
            artifacts = {"receipt": (RECEIPT, expected), "features": (FEATURES, inference["input_sha256"]["features.parquet"]),
                         "predictions": (PREDICTIONS, inference["predictions_sha256"])}
            for name, (path, digest) in artifacts.items():
                registry.register_artifact(name, TRIAL, name, root / path, "research")
                if registry.get_artifact(name)["sha256"] != digest:
                    raise ValueError(f"paired {name} artifact changed during capture")
            registry.transition(TRIAL, "pair-complete", "succeeded", {"receipt": expected})
        except (Exception, KeyboardInterrupt):
            if registry.get_trial(TRIAL)["state"] == "running":
                registry.transition(TRIAL, "pair-incomplete", "interrupted", {})
            raise
    return verify(root, expected)


def verify(directory, expected_receipt_sha256):
    _require_hash(expected_receipt_sha256)
    root = Path(directory).resolve(strict=True)
    receipt = json.loads(_checked_bytes(root / RECEIPT, expected_receipt_sha256))
    attempt_id = "holdout-inference:" + TRIAL
    with prospective_live._read_registry(root / "registry.sqlite") as registry:
        trial = registry.get_trial(TRIAL)
        attempt = registry.get_attempt(attempt_id)
        inference = receipt["inference"]
        definition = trial["definition"]
        complete = registry.connection.execute(
            "SELECT details FROM events WHERE event_key='pair-complete' AND trial_id=? AND new_state='succeeded'",
            (TRIAL,),
        ).fetchone()
        if (trial["state"] != "succeeded" or attempt["status"] != "succeeded" or attempt["trial_id"] != TRIAL
                or attempt["stage"] != "holdout-inference" or attempt["result"]["exit_code"] != 0
                or attempt["result"]["timed_out"] or attempt["result"] != inference["runner"]
                or attempt["external_job_id"] != inference["job_name"] or attempt_id != inference["attempt_id"]
                or complete is None or json.loads(complete[0]) != {"receipt": expected_receipt_sha256}
                or receipt["definition"] != definition or receipt["round"] != definition["round"]
                or receipt["scoring"] != definition["scoring"] or receipt["timestamp_source"] != "local UTC clock"):
            raise ValueError("receipt differs from the completed paired capture")
        prospective_live._check_window(receipt["round"], receipt["frozen_at"])
        if not _timestamp(trial["created_at"]) <= _timestamp(attempt["ended_at"]) <= _timestamp(receipt["frozen_at"]):
            raise ValueError("paired capture times are inconsistent")
        artifacts = {name: registry.get_artifact(name) for name in ("receipt", "features", "predictions")}
        for name, artifact in artifacts.items():
            if (artifact["trial_id"], artifact["kind"], artifact["visibility"]) != (TRIAL, name, "research"):
                raise ValueError("invalid paired capture artifact")
        if (artifacts["receipt"]["sha256"] != expected_receipt_sha256
                or artifacts["features"]["sha256"] != inference["input_sha256"]["features.parquet"]
                or artifacts["predictions"]["sha256"] != receipt["predictions_sha256"]
                or receipt["predictions_sha256"] != inference["predictions_sha256"]
                or any(inference["input_sha256"][name + ".txt"] != digest for name, digest in definition["model_sha256"].items())):
            raise ValueError("paired capture artifact hashes differ")
    live = pd.read_parquet(BytesIO(_checked_bytes(root / FEATURES, artifacts["features"]["sha256"])))
    predictions = pd.read_parquet(BytesIO(_checked_bytes(root / PREDICTIONS, receipt["predictions_sha256"])))
    if receipt["rows"] != len(predictions) or receipt["coverage_sha256"] != _check_predictions(predictions, live, receipt["round"]):
        raise ValueError("paired capture coverage differs")
    return {**receipt, "receipt_sha256": expected_receipt_sha256}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    capturing = actions.add_parser("capture")
    capturing.add_argument("capture_directory")
    capturing.add_argument("receipt_sha256")
    capturing.add_argument("comparison_directory")
    capturing.add_argument("output_directory")
    verification = actions.add_parser("verify")
    verification.add_argument("directory")
    verification.add_argument("receipt_sha256")
    args = parser.parse_args()
    try:
        if args.action == "capture":
            result = capture(PublicRounds(), args.capture_directory, args.receipt_sha256,
                             args.comparison_directory, args.output_directory)
        else:
            result = verify(args.directory, args.receipt_sha256)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"{exc}\n")
    print(_json({key: result[key] for key in ("round", "rows", "coverage_sha256", "predictions_sha256", "receipt_sha256", "frozen_at")}))


if __name__ == "__main__":
    main()
