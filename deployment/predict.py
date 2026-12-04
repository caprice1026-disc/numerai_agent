"""Numerai Model Upload向けの固定予測関数を生成する。"""


def make_predict(model, features, missing_features):
    if (not isinstance(features, list) or not features
            or any(not isinstance(name, str) or not name.startswith("feature_") for name in features)
            or len(set(features)) != len(features)):
        raise ValueError("features must be non-empty unique feature names")
    if (not isinstance(missing_features, list) or any(not isinstance(name, str) for name in missing_features)
            or len(set(missing_features)) != len(missing_features)
            or not set(missing_features).issubset(features)):
        raise ValueError("missing_features must list permitted features")
    if not callable(getattr(model, "predict", None)) or not callable(getattr(model, "feature_name", None)):
        raise ValueError("model must expose predict and feature_name")
    if model.feature_name() != features:
        raise ValueError("model feature order does not match")
    frozen_features = tuple(features)
    frozen_missing = frozenset(missing_features)

    def predict(live_features, live_benchmark_models):
        import numpy as np
        import pandas as pd

        if (not isinstance(live_features, pd.DataFrame) or live_features.empty
                or not live_features.columns.is_unique or not live_features.index.is_unique):
            raise ValueError("live input must have unique columns and non-empty unique index")
        index = live_features.index
        if isinstance(index, pd.MultiIndex):
            missing_index = any(index.get_level_values(level).isna().any() for level in range(index.nlevels))
        else:
            missing_index = index.isna().any()
        if missing_index:
            raise ValueError("live input index must not contain missing values")
        if not set(frozen_features).issubset(live_features.columns):
            raise ValueError("live input is missing required features")
        for name in frozen_features:
            column = live_features[name]
            if (not pd.api.types.is_numeric_dtype(column) or pd.api.types.is_bool_dtype(column)
                    or pd.api.types.is_complex_dtype(column)):
                raise ValueError(f"{name} must be numeric")
            values = column.to_numpy(dtype=float, na_value=np.nan)
            if np.isinf(values).any() or (name not in frozen_missing and np.isnan(values).any()):
                raise ValueError(f"{name} contains invalid values")
        values = np.asarray(model.predict(live_features.loc[:, list(frozen_features)], num_threads=1))
        if (values.ndim != 1 or len(values) != len(live_features)
                or not np.issubdtype(values.dtype, np.number) or np.iscomplexobj(values)
                or not np.isfinite(values).all()):
            raise ValueError("model returned invalid predictions")
        return pd.Series(values, index=live_features.index, name="prediction").rank(method="average", pct=True).to_frame()

    return predict
