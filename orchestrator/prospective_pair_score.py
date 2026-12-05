"""確定した公開ラウンドの保存済み予測を同じ銘柄集合で比較する。"""

import argparse
import hashlib
from importlib.metadata import version
from io import BytesIO
from pathlib import Path
from platform import python_version

import pandas as pd
from pyarrow.parquet import ParquetFile

from evaluation import scorer
from evaluation.holdout import _hash
from orchestrator.prospective_corr import MAX_LABEL_BYTES, _checked_bytes, _require_resolved
from registry.store import _json


SCORING_VERSION = "numerai-tools-0.4.3-prospective-paired-corr-v1"
PREDICTIONS = "inference/output/predictions.parquet"
RESULT_NAME = "observed-pair-corr.json"
LIBRARIES = ("numerai-tools", "numpy", "scipy", "pandas", "pyarrow")
CODE = ("orchestrator/prospective_pair_score.py", "orchestrator/prospective_corr.py", "evaluation/scorer.py")


def scoring_spec():
    """予測を固定するときに登録する採点コード、実行版、指標を返す。"""
    runtime = {"python": python_version(), **{name: version(name) for name in LIBRARIES}}
    if runtime["numerai-tools"] != "0.4.3":
        raise ValueError("paired scoring requires numerai-tools 0.4.3")
    repository = Path(__file__).resolve().parents[1]
    return {"version": SCORING_VERSION, "primary_statistic": "candidate_minus_baseline_same_day_numerai_corr",
            "runtime": runtime, "code_sha256": {name: hashlib.sha256((repository / name).read_bytes()).hexdigest() for name in CODE}}


def _score_pair(label_bytes, prediction_bytes, round_info, expected_rows):
    target = round_info["target"]
    expected = {*scorer.KEYS, "data_type", target}
    parquet = ParquetFile(BytesIO(label_bytes))
    names = parquet.schema_arrow.names
    if len(names) != len(expected) or set(names) != expected:
        raise ValueError("labels require the exact date, ticker, data_type and target columns")
    if parquet.metadata.num_rows != expected_rows:
        raise ValueError("label row count differs from the frozen predictions")
    labels = parquet.read().to_pandas()
    if not labels["data_type"].eq("validation").fillna(False).all():
        raise ValueError("labels are not all validation rows")
    predictions = pd.read_parquet(BytesIO(prediction_bytes))
    if predictions.columns.tolist() != scorer.KEYS + ["candidate", "baseline"] or len(predictions) != expected_rows:
        raise ValueError("invalid paired prediction columns or row count")
    targets = labels[scorer.KEYS + [target]].rename(columns={target: "target"})
    candidate = predictions[scorer.KEYS + ["candidate"]].rename(columns={"candidate": "prediction"})
    baseline = predictions[scorer.KEYS + ["baseline"]].rename(columns={"baseline": "prediction"})
    metrics = scorer.score(targets, candidate, baseline, SCORING_VERSION)
    if [row["date"] for row in metrics["daily"]] != [round_info["date"]]:
        raise ValueError("label date differs from the public round")
    return metrics


def run(api, pair_directory, receipt_sha256, label_path, label_sha256):
    """登録済みの予測と確定ラベルを照合し、一度だけ比較結果を書き出す。"""
    from orchestrator.prospective_pair import verify

    if not all(_hash(digest) for digest in (receipt_sha256, label_sha256)):
        raise ValueError("receipt and label SHA-256 digests are required")
    root = Path(pair_directory).resolve(strict=True)
    output = root / RESULT_NAME
    if output.exists() or output.is_symlink():
        raise FileExistsError("capture already contains a paired score record")
    capture = verify(root, expected_receipt_sha256=receipt_sha256)
    coverage_sha256 = capture["coverage_sha256"]
    if (capture["receipt_sha256"] != receipt_sha256 or not _hash(coverage_sha256)
            or type(capture["rows"]) is not int or capture["rows"] < 2):
        raise ValueError("invalid frozen pair receipt")
    scoring = scoring_spec()
    if _json(capture["scoring"]) != _json(scoring):
        raise ValueError("scoring specification differs from the frozen pair; labels were not read")
    round_info = _require_resolved(api, capture["round"])
    prediction_bytes = _checked_bytes(root / PREDICTIONS, capture["predictions_sha256"])
    label_bytes = _checked_bytes(Path(label_path), label_sha256, MAX_LABEL_BYTES)
    metrics = _score_pair(label_bytes, prediction_bytes, capture["round"], capture["rows"])
    if metrics["key_sha256"] != coverage_sha256:
        raise ValueError("paired score coverage differs from the frozen predictions")
    result = {"kind": "local single-date paired comparison", "round": round_info, "rows": capture["rows"],
              "receipt_sha256": receipt_sha256, "predictions_sha256": capture["predictions_sha256"], "coverage_sha256": coverage_sha256,
              "labels_projection_sha256": label_sha256, "labels_origin": "operator-supplied projection",
              "scoring": scoring, "metrics": metrics}
    with output.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(_json(result) + "\n")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pair_directory")
    parser.add_argument("receipt_sha256")
    parser.add_argument("label_path")
    parser.add_argument("label_sha256")
    args = parser.parse_args()
    from orchestrator.prospective_pair import PublicRounds

    try:
        result = run(PublicRounds(), args.pair_directory, args.receipt_sha256, args.label_path, args.label_sha256)
    except (ValueError, OSError) as exc:
        parser.exit(1, f"{exc}\n")
    print(_json(result))


if __name__ == "__main__":
    main()
