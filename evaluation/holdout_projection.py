"""ホールドアウトの列投影と採点対象キーを照合する。"""

import hashlib
from io import BytesIO
import json

import pandas as pd
from pyarrow.parquet import ParquetFile

from evaluation import scorer
from evaluation.holdout import _date


def _check_schema(parquet, required):
    names = parquet.schema_arrow.names
    if len(names) != len(set(names)) or not set(required).issubset(names):
        raise ValueError("holdout Parquet schema must contain unique declared columns")


def _check_target(target):
    if not isinstance(target, str) or not target.startswith("target_"):
        raise ValueError("holdout target must be an explicit target column")


def load_features(dataset_bytes, features, cohort) -> tuple[ParquetFile, pd.DataFrame, pd.MultiIndex]:
    """ラベル列を読み込まず、特徴量投影と採点に使う正規化済みキーを返す。"""
    if not isinstance(cohort, dict):
        raise ValueError("expected frozen holdout cohort")
    target = cohort.get("target")
    _check_target(target)
    if (not isinstance(features, list) or not features
            or any(not isinstance(name, str) or not name.startswith("feature_") for name in features)
            or len(set(features)) != len(features)):
        raise ValueError("holdout features must be ordered unique feature columns")
    parquet = ParquetFile(BytesIO(dataset_bytes))
    columns = scorer.KEYS + features
    _check_schema(parquet, columns + [target])
    frame = parquet.read(columns=columns).to_pandas()[columns]
    keys = scorer._prepare(frame[scorer.KEYS].assign(_key_check=0), "_key_check").index
    if not _date(cohort.get("start")) <= keys[0][0].date() <= keys[-1][0].date() <= _date(cohort.get("end")):
        raise ValueError("holdout feature dates are outside the frozen holdout cohort")
    canonical = [[day.date().isoformat(), ticker] for day, ticker in keys]
    encoded = json.dumps(canonical, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if hashlib.sha256(encoded).hexdigest() != cohort.get("coverage_sha256"):
        raise ValueError("holdout feature coverage differs from the frozen cohort")
    return parquet, frame, keys


def verify_predictions(predictions, keys) -> None:
    """候補と基準の予測値が同じ採点キーに揃っていることを確認する。"""
    values = ["candidate", "baseline"]
    if (not isinstance(predictions, pd.DataFrame) or not predictions.columns.is_unique
            or set(predictions.columns) != set(scorer.KEYS + values)):
        raise ValueError("holdout prediction columns must contain only the keys, candidate and baseline")
    for name in values:
        if not scorer._prepare(predictions, name).index.equals(keys):
            raise ValueError("holdout prediction keys differ from the frozen cohort")


def load_targets(parquet, target) -> pd.DataFrame:
    """指定されたラベル列とキーだけを読み込み、採点用の列名に揃える。"""
    _check_target(target)
    columns = scorer.KEYS + [target]
    _check_schema(parquet, columns)
    return parquet.read(columns=columns).to_pandas()[columns].rename(columns={target: "target"})
