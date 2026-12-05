"""確定した公開ラウンドの保存予測をローカルで単日採点する。"""

import argparse
from datetime import datetime, timezone
import hashlib
from importlib.metadata import version
from io import BytesIO
import json
import math
from pathlib import Path
import re

from numerapi import NumerAPI
import pandas as pd
from pyarrow.parquet import ParquetFile

from evaluation import scorer
from monitoring.live import _timestamp
from orchestrator import prospective_live
from registry.store import _json


SCORER_VERSION = "numerai-tools-0.4.3-single-date-corr-v1"
MAX_LABEL_BYTES = 16 * 1024 * 1024
RESULT_NAME = "observed-corr.json"


def _require_resolved(api, captured):
    rows = api.list_rounds(number=captured["number"], limit=2)
    if len(rows) != 1:
        raise ValueError("expected exactly one matching public round")
    row = rows[0]
    identity = {"number": captured["number"], "id": captured["id"], "target": captured["target"],
                "dataDatestamp": int(captured["date"].replace("-", ""))}
    if any(row.get(key) != value for key, value in identity.items()):
        raise ValueError("public round identity differs from the frozen receipt")
    if row.get("resolvedGeneral") is not True:
        raise ValueError("public round is not resolved; labels were not read")
    checked_at = datetime.now(timezone.utc)
    resolve_time = _timestamp(row.get("resolveTime"))
    if checked_at < max(resolve_time, _timestamp(captured["resolveTime"])):
        raise ValueError("public round has not passed its resolution time; labels were not read")
    return {**identity, "resolvedGeneral": True, "resolveTime": resolve_time.isoformat(),
            "checked_at": checked_at.isoformat()}


def _checked_bytes(path, expected_digest, limit=None):
    if not prospective_live._regular(path):
        raise ValueError("expected a regular input file")
    with path.open("rb") as stream:
        payload = stream.read(limit + 1) if limit is not None else stream.read()
    if limit is not None and len(payload) > limit:
        raise ValueError("labels projection exceeds the size limit")
    if hashlib.sha256(payload).hexdigest() != expected_digest:
        raise ValueError(f"{path.name} SHA-256 does not match")
    return payload


def _local_corr(label_bytes, prediction_bytes, round_info, expected_rows):
    target = round_info["target"]
    expected = {"date", "numerai_ticker", "data_type", target}
    parquet = ParquetFile(BytesIO(label_bytes))
    names = parquet.schema_arrow.names
    if len(names) != len(expected) or set(names) != expected:
        raise ValueError("labels require the exact date, ticker, data_type and target columns")
    if parquet.metadata.num_rows != expected_rows:
        raise ValueError("label row count differs from the frozen predictions")
    labels = parquet.read().to_pandas()
    if not labels["data_type"].eq("validation").fillna(False).all():
        raise ValueError("labels are not all validation rows")
    predictions = pd.read_csv(BytesIO(prediction_bytes), dtype={"numerai_ticker": str}, keep_default_na=False)
    label_values = scorer._prepare(labels.rename(columns={target: "target"}), "target")
    prediction_values = scorer._prepare(predictions, "prediction")
    if not label_values.index.equals(prediction_values.index):
        raise ValueError("label and prediction date/ticker keys must match exactly")
    dates = label_values.index.get_level_values("date").strftime("%Y-%m-%d")
    if set(dates) != {round_info["date"]}:
        raise ValueError("label date differs from the public round")
    if len(labels) < 2 or label_values["target"].nunique() < 2 or prediction_values["prediction"].nunique() < 2:
        raise ValueError("correlation requires at least two rows and non-constant values")
    value = float(scorer.numerai_corr(prediction_values, label_values["target"])["prediction"])
    if not math.isfinite(value):
        raise ValueError("correlation is not finite")
    return value


def run(api, capture_directory, receipt_sha256, label_path, label_sha256):
    if any(not re.fullmatch(r"[0-9a-f]{64}", digest) for digest in (receipt_sha256, label_sha256)):
        raise ValueError("receipt and label SHA-256 digests are required")
    root = Path(capture_directory).resolve(strict=True)
    result_path = root / RESULT_NAME
    if result_path.exists() or result_path.is_symlink():
        raise FileExistsError("capture already contains a score record")
    capture = prospective_live.verify(root, expected_receipt_sha256=receipt_sha256)
    receipt = json.loads(_checked_bytes(root / prospective_live.ARTIFACTS["receipt"], receipt_sha256))
    captured = receipt["definition"]["round"]
    public = _require_resolved(api, captured)
    if version("numerai-tools") != "0.4.3":
        raise ValueError("scoring requires numerai-tools 0.4.3")
    prediction_bytes = _checked_bytes(root / prospective_live.ARTIFACTS["predictions"], capture["predictions_sha256"])
    label_bytes = _checked_bytes(Path(label_path), label_sha256, MAX_LABEL_BYTES)
    corr = _local_corr(label_bytes, prediction_bytes, captured, capture["rows"])
    result = {"kind": "local single-date observation", "scorer_version": SCORER_VERSION,
              "scoring_code_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              "key_validation_code_sha256": hashlib.sha256(Path(scorer.__file__).read_bytes()).hexdigest(),
              "round": public, "candidate_id": receipt["definition"]["candidate_id"], "date": captured["date"],
              "rows": capture["rows"], "local_corr": corr, "receipt_sha256": receipt_sha256,
              "predictions_sha256": capture["predictions_sha256"], "labels_projection_sha256": label_sha256,
              "labels_origin": "operator-supplied projection"}
    with result_path.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(_json(result) + "\n")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture_directory")
    parser.add_argument("receipt_sha256")
    parser.add_argument("labels")
    parser.add_argument("labels_sha256")
    args = parser.parse_args()
    try:
        result = run(NumerAPI(show_progress_bars=False), args.capture_directory,
                     args.receipt_sha256, args.labels, args.labels_sha256)
    except (ValueError, OSError) as exc:
        parser.exit(1, f"{exc}\n")
    print(_json(result))


if __name__ == "__main__":
    main()
