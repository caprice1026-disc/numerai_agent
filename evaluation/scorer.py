"""同じ日付・銘柄の対象集合でNumerai Corrを計算する。"""

import hashlib
from importlib.metadata import version
import json

import numpy as np
import pandas as pd
from numerai_tools.scoring import numerai_corr


KEYS = ["date", "numerai_ticker"]


def _prepare(frame, value_column):
    if not isinstance(frame, pd.DataFrame) or frame.empty or not frame.columns.is_unique:
        raise ValueError(f"{value_column}: expected a non-empty table with unique columns")
    required = KEYS + [value_column]
    if not set(required).issubset(frame.columns):
        raise ValueError(f"{value_column}: missing required columns")
    result = frame.loc[:, required].copy()
    if result[KEYS].isna().any().any():
        raise ValueError(f"{value_column}: missing key")
    if not result["numerai_ticker"].map(lambda value: isinstance(value, str) and bool(value.strip())).all():
        raise ValueError(f"{value_column}: ticker must be a non-empty string")
    try:
        if pd.api.types.is_numeric_dtype(result["date"]):
            raise ValueError("numeric dates are not supported")
        dates = pd.to_datetime(result["date"], format="%Y-%m-%d", errors="raise")
        if dates.dt.tz is not None:
            if str(dates.dt.tz) != "UTC":
                raise ValueError("timezone must be UTC")
            dates = dates.dt.tz_localize(None)
        if dates.isna().any() or (dates.dt.normalize() != dates).any():
            raise ValueError("dates must be calendar dates")
        result["date"] = dates
    except (TypeError, ValueError, AttributeError) as exc:
        raise ValueError(f"{value_column}: invalid date") from exc
    if result.duplicated(KEYS).any():
        raise ValueError(f"{value_column}: duplicate key")
    if (not pd.api.types.is_numeric_dtype(result[value_column])
            or pd.api.types.is_bool_dtype(result[value_column])
            or pd.api.types.is_complex_dtype(result[value_column])):
        raise ValueError(f"{value_column}: values must be numeric")
    values = result[value_column].to_numpy(dtype=float, na_value=np.nan)
    if not np.isfinite(values).all():
        raise ValueError(f"{value_column}: values must be finite")
    return result.set_index(KEYS).sort_index()


def score(targets, candidate, baseline, spec_version):
    if not isinstance(spec_version, str) or not spec_version.strip():
        raise ValueError("spec_version must be a non-empty string")
    target = _prepare(targets, "target")
    candidate = _prepare(candidate, "prediction").rename(columns={"prediction": "candidate"})
    baseline = _prepare(baseline, "prediction").rename(columns={"prediction": "baseline"})
    if not target.index.equals(candidate.index) or not target.index.equals(baseline.index):
        raise ValueError("target and prediction key sets must match exactly")

    data = target.join(candidate).join(baseline).reset_index()
    records = []
    for day, group in data.groupby("date", sort=True):
        if len(group) < 2 or any(group[column].nunique() < 2 for column in ("target", "candidate", "baseline")):
            raise ValueError(f"{day.date()}: correlation undefined for constant or insufficient data")
        values = numerai_corr(group[["candidate", "baseline"]], group["target"])
        if not np.isfinite(values.to_numpy()).all():
            raise ValueError(f"{day.date()}: non-finite correlation")
        candidate_score = float(values["candidate"])
        baseline_score = float(values["baseline"])
        records.append({"date": day.date().isoformat(), "count": len(group),
                        "candidate": candidate_score, "baseline": baseline_score,
                        "difference": candidate_score - baseline_score})

    keys = [[day.date().isoformat(), ticker] for day, ticker in target.index]
    key_bytes = json.dumps(keys, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    by_year = {}
    for record in records:
        by_year.setdefault(record["date"][:4], []).append(record["difference"])
    return {
        "spec_version": spec_version,
        "numerai_tools_version": version("numerai-tools"),
        "key_sha256": hashlib.sha256(key_bytes).hexdigest(),
        "daily": records,
        "mean_difference": float(np.mean([record["difference"] for record in records])),
        "yearly_mean_difference": {year: float(np.mean(values)) for year, values in by_year.items()},
    }
