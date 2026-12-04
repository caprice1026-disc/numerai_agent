"""固定Parquet snapshotのhash、列順、型とキーを検証する。"""

import hashlib
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as parquet


def load_snapshot(path, expected_sha256, features, target, missing_features):
    if (not isinstance(expected_sha256, str) or len(expected_sha256) != 64
            or any(character not in "0123456789abcdef" for character in expected_sha256)):
        raise ValueError("expected_sha256 must be a lowercase SHA-256 digest")
    if (not isinstance(features, list) or not features
            or any(not isinstance(name, str) or not name.startswith("feature_") for name in features)
            or len(set(features)) != len(features)):
        raise ValueError("features must be a non-empty ordered list of unique feature names")
    if not isinstance(target, str) or not target.startswith("target_"):
        raise ValueError("target must name an explicit target column")
    if (not isinstance(missing_features, list) or any(not isinstance(name, str) for name in missing_features)
            or len(set(missing_features)) != len(missing_features)
            or not set(missing_features).issubset(features)):
        raise ValueError("missing_features must list unique permitted feature names")
    path = Path(path)
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    if digest.hexdigest() != expected_sha256:
        raise ValueError("snapshot hash does not match")
    schema = parquet.read_schema(path)
    if len(set(schema.names)) != len(schema.names):
        raise ValueError("snapshot contains duplicate column names")
    required = ["date", "numerai_ticker", target] + features
    if not set(required).issubset(schema.names):
        raise ValueError("snapshot is missing required columns")
    present_order = [name for name in schema.names if name in set(features)]
    if present_order != features:
        raise ValueError("snapshot feature order does not match")
    data = pd.read_parquet(path, columns=required)
    check = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            check.update(block)
    if check.hexdigest() != expected_sha256:
        raise ValueError("snapshot changed while reading")
    if data.empty or data[["date", "numerai_ticker"]].isna().any().any():
        raise ValueError("snapshot has no rows or has a missing key")
    if not data["numerai_ticker"].map(lambda value: isinstance(value, str) and bool(value.strip())).all():
        raise ValueError("ticker must be a non-empty string")
    if data["date"].map(lambda value: isinstance(value, (int, float, bool, np.number))).any():
        raise ValueError("numeric dates are not supported")
    try:
        dates = pd.to_datetime(data["date"], format="%Y-%m-%d", errors="raise")
        if dates.isna().any() or dates.dt.tz is not None or (dates.dt.normalize() != dates).any():
            raise ValueError("date must be a timezone-free calendar date")
    except (TypeError, ValueError, AttributeError) as exc:
        raise ValueError("invalid date") from exc
    data["date"] = dates
    if data.duplicated(["date", "numerai_ticker"]).any():
        raise ValueError("snapshot contains duplicate keys")
    for name in [target] + features:
        column = data[name]
        if (not pd.api.types.is_numeric_dtype(column) or pd.api.types.is_bool_dtype(column)
                or pd.api.types.is_complex_dtype(column)):
            raise ValueError(f"{name} must be numeric")
        if not np.isfinite(column.dropna().to_numpy(dtype=float)).all():
            raise ValueError(f"{name} contains non-finite values")
        if name in features and name not in missing_features and column.isna().any():
            raise ValueError(f"{name} contains disallowed missing values")
    return data
