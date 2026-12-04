"""特徴量だけから２つの固定 LightGBM モデルで予測する。"""

import importlib.util
import json
from pathlib import Path
import sys

import cloudpickle
import lightgbm as lgb
import pandas as pd


root = Path("/input")
settings = json.loads((root / "settings.json").read_text(encoding="utf-8"))
runtime = {"python": f"{sys.version_info.major}.{sys.version_info.minor}",
           "lightgbm": lgb.__version__, "cloudpickle": cloudpickle.__version__}
if settings["runtime"] != runtime:
    raise ValueError("inference runtime mismatch")
features = settings["features"]
data = pd.read_parquet(root / "features.parquet")
keys = ["date", "numerai_ticker"]
if data.columns.tolist() != keys + features:
    raise ValueError("inference input must contain only keys and fixed features")
spec = importlib.util.spec_from_file_location("trusted_prediction", root / "predict.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
live = data.set_index(keys)[features]
outputs = []
for name in ("candidate", "baseline"):
    model = lgb.Booster(model_str=(root / (name + ".txt")).read_text(encoding="utf-8"))
    predict = module.make_predict(model, features, settings["missing_features"])
    outputs.append(predict(live, None).rename(columns={"prediction": name}))
result = outputs[0].join(outputs[1], validate="one_to_one").reset_index()
result.to_parquet("/output/predictions.parquet", index=False)
