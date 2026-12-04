"""明示されたラベル時刻に基づくwalk-forward分割。"""

import hashlib
import json

import numpy as np
import pandas as pd


def _key_hash(frame):
    ordered = frame.sort_values(["date", "numerai_ticker"])
    keys = [[date.date().isoformat(), ticker] for date, ticker in zip(ordered["date"], ordered["numerai_ticker"])]
    encoded = json.dumps(keys, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def split_fold(rows, training_cutoff, validation_start, validation_end, target_column="target"):
    """各日付の行をまとめ、未成熟または重複する学習ラベルを除外する。"""
    if not isinstance(target_column, str) or not target_column:
        raise ValueError("target_column must be a non-empty string")
    required = {"date", "numerai_ticker", "label_start", "label_end", "label_available_at", target_column}
    if not isinstance(rows, pd.DataFrame) or rows.empty or not rows.columns.is_unique:
        raise ValueError("rows must be a non-empty table with unique columns")
    if not required.issubset(rows.columns):
        raise ValueError("missing required columns")
    data = rows.copy()
    if data[["date", "numerai_ticker"]].isna().any().any():
        raise ValueError("missing key")
    if not data["numerai_ticker"].map(lambda value: isinstance(value, str) and bool(value.strip())).all():
        raise ValueError("ticker must be a non-empty string")
    try:
        for column in ("date", "label_start", "label_end", "label_available_at"):
            if data[column].map(lambda value: isinstance(value, (int, float, bool, np.number))).any():
                raise ValueError("numeric timestamps are not supported")
            data[column] = pd.to_datetime(data[column], utc=True, errors="raise", format="mixed")
            if data[column].isna().any():
                raise ValueError("missing timestamp")
        if any(isinstance(value, (int, float, bool)) for value in (training_cutoff, validation_start, validation_end)):
            raise ValueError("numeric timestamps are not supported")
        cutoff, start, end = [pd.to_datetime(value, utc=True, errors="raise")
                              for value in (training_cutoff, validation_start, validation_end)]
    except (ValueError, TypeError) as exc:
        raise ValueError("invalid timestamp") from exc
    if any(pd.isna(value) for value in (cutoff, start, end)) or not cutoff < start <= end:
        raise ValueError("cutoff must precede the validation interval")
    if start.normalize() != start or end.normalize() != end:
        raise ValueError("validation boundaries must be UTC calendar days")
    if (data["date"].dt.normalize() != data["date"]).any():
        raise ValueError("date must identify a UTC calendar day")
    if data.duplicated(["date", "numerai_ticker"]).any():
        raise ValueError("duplicate key")
    if (not pd.api.types.is_numeric_dtype(data[target_column])
            or pd.api.types.is_bool_dtype(data[target_column])
            or pd.api.types.is_complex_dtype(data[target_column])):
        raise ValueError("target must be numeric")
    observed = data[target_column].dropna().to_numpy(dtype=float)
    if not np.isfinite(observed).all():
        raise ValueError("target must be finite when present")
    if (data["label_start"] > data["label_end"]).any() or (data["date"] > data["label_start"]).any():
        raise ValueError("invalid label interval")
    if (data["label_available_at"] < data["label_end"]).any():
        raise ValueError("label availability precedes label end")
    time_columns = ["label_start", "label_end", "label_available_at"]
    if data.groupby("date")[time_columns].nunique(dropna=False).gt(1).any().any():
        raise ValueError("label timing must be consistent within each date")

    validation_mask = data["date"].between(start, end)
    validation = data.loc[validation_mask].copy()
    if validation.empty:
        raise ValueError("empty validation interval")
    first_validation_label = validation["label_start"].min()
    before_validation = data["date"] < start
    available = data["label_available_at"] <= cutoff
    nonoverlap = data["label_end"] < first_validation_label
    mature = data[target_column].notna()
    training_mask = before_validation & available & nonoverlap & mature
    training = data.loc[training_mask].copy()
    if training.empty:
        raise ValueError("empty eligible training set")
    exclusions = {
        "unavailable": int((before_validation & ~available).sum()),
        "overlapping_label": int((before_validation & ~nonoverlap).sum()),
        "missing_target": int((before_validation & ~mature).sum()),
    }
    excluded = data.loc[before_validation & ~training_mask, ["date"]].copy()
    excluded["unavailable"] = (~available).loc[excluded.index]
    excluded["overlapping_label"] = (~nonoverlap).loc[excluded.index]
    excluded["missing_target"] = (~mature).loc[excluded.index]
    excluded_dates = []
    for day, group in excluded.groupby("date", sort=True):
        excluded_dates.append({"date": day.date().isoformat(), "count": len(group),
                               "reasons": {name: int(group[name].sum()) for name in exclusions}})
    return training, validation, {"training_cutoff": cutoff.isoformat(),
                                  "target_column": target_column,
                                  "validation_start": start.isoformat(),
                                  "validation_end": end.isoformat(),
                                  "training_key_sha256": _key_hash(training),
                                  "validation_key_sha256": _key_hash(validation),
                                  "training_dates": sorted(training["date"].dt.strftime("%Y-%m-%d").unique().tolist()),
                                  "validation_dates": sorted(validation["date"].dt.strftime("%Y-%m-%d").unique().tolist()),
                                  "exclusions": exclusions,
                                  "excluded_training_dates": excluded_dates}
