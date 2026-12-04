"""単一CPUスレッドの固定LightGBM baseline。"""

import ctypes
import sys
import time

import lightgbm as lgb
import numpy as np
import pandas as pd


def peak_process_memory_bytes():
    if sys.platform == "win32":
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]

        counters = Counters()
        counters.cb = ctypes.sizeof(counters)
        current_process = ctypes.windll.kernel32.GetCurrentProcess
        current_process.restype = wintypes.HANDLE
        memory_info = ctypes.windll.psapi.GetProcessMemoryInfo
        memory_info.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
        memory_info.restype = wintypes.BOOL
        if not memory_info(current_process(), ctypes.byref(counters), counters.cb):
            raise OSError("cannot read peak process memory")
        return counters.PeakWorkingSetSize
    import resource

    value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(value if sys.platform == "darwin" else value * 1024)


def train_predict(training, validation, features, target, seed, *, num_leaves=15):
    if (not isinstance(features, list) or not features
            or any(not isinstance(name, str) or not name.startswith("feature_") for name in features)
            or len(set(features)) != len(features)):
        raise ValueError("features must be unique ordered feature names")
    if type(seed) is not int or not 0 <= seed < 2**31:
        raise ValueError("seed must be an integer between 0 and 2**31 - 1")
    if type(num_leaves) is not int or num_leaves not in (7, 15, 31):
        raise ValueError("num_leaves must be one of the permitted values")
    if not isinstance(target, str) or not target.startswith("target_"):
        raise ValueError("target must name an explicit target column")
    dates = []
    for name, frame in (("training", training), ("validation", validation)):
        if not isinstance(frame, pd.DataFrame) or frame.empty or not frame.columns.is_unique:
            raise ValueError(f"{name}: expected non-empty table with unique columns")
        required = ["date", "numerai_ticker"] + features + ([target] if name == "training" else [])
        if not set(required).issubset(frame.columns):
            raise ValueError(f"{name}: missing required columns")
        if [column for column in frame.columns if column in features] != features:
            raise ValueError(f"{name}: feature order mismatch")
        if frame[["date", "numerai_ticker"]].isna().any().any() or frame.duplicated(["date", "numerai_ticker"]).any():
            raise ValueError(f"{name}: missing or duplicate key")
        if frame["date"].map(lambda value: isinstance(value, (int, float, bool, np.number))).any():
            raise ValueError(f"{name}: invalid date")
        try:
            parsed = pd.to_datetime(frame["date"], utc=True, errors="raise", format="mixed")
            if parsed.isna().any() or (parsed.dt.normalize() != parsed).any():
                raise ValueError("date is not a calendar day")
        except (ValueError, TypeError) as exc:
            raise ValueError(f"{name}: invalid date") from exc
        if not frame["numerai_ticker"].map(lambda value: isinstance(value, str) and bool(value.strip())).all():
            raise ValueError(f"{name}: invalid ticker")
        if pd.DataFrame({"date": parsed, "ticker": frame["numerai_ticker"]}).duplicated().any():
            raise ValueError(f"{name}: duplicate key after date normalization")
        dates.append(parsed)
        for feature in features:
            column = frame[feature]
            if (not pd.api.types.is_numeric_dtype(column) or pd.api.types.is_bool_dtype(column)
                    or pd.api.types.is_complex_dtype(column)):
                raise ValueError(f"{name}: feature must be numeric")
            if np.isinf(column.to_numpy(dtype=float, na_value=np.nan)).any():
                raise ValueError(f"{name}: feature must not contain infinity")
    if dates[0].max() >= dates[1].min():
        raise ValueError("training dates must precede validation dates")
    labels = training[target]
    if (not pd.api.types.is_numeric_dtype(labels) or pd.api.types.is_bool_dtype(labels)
            or pd.api.types.is_complex_dtype(labels)):
        raise ValueError("target must be numeric")
    if not np.isfinite(labels.to_numpy(dtype=float, na_value=np.nan)).all():
        raise ValueError("training target must be finite")

    parameters = {"objective": "regression", "learning_rate": 0.05, "num_leaves": num_leaves,
                  "min_data_in_leaf": 20, "verbosity": -1, "num_threads": 1,
                  "seed": seed, "deterministic": True, "force_col_wise": True}
    started = time.perf_counter()
    dataset = lgb.Dataset(training[features], label=labels, feature_name=features)
    model = lgb.train(parameters, dataset, num_boost_round=50)
    predictions = model.predict(validation[features], num_threads=1)
    elapsed = time.perf_counter() - started
    if not np.isfinite(predictions).all():
        raise ValueError("baseline predictions are not finite")
    result = validation[["date", "numerai_ticker"]].copy()
    result["prediction"] = predictions
    return result, model, {"parameters": parameters, "num_boost_round": 50, "features": features.copy(),
                           "target": target, "elapsed_seconds": elapsed,
                           "process_peak_memory_bytes": peak_process_memory_bytes()}
