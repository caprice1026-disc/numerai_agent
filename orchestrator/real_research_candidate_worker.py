"""固定 baseline と同じ入力で num_leaves=7 を学習する。"""

import json
from pathlib import Path
import sys

import pandas as pd

sys.path.insert(0, "/input")
from baseline import train_predict

settings = json.loads(Path("/input/settings.json").read_text(encoding="utf-8"))
training = pd.read_parquet("/input/training.parquet")
validation = pd.read_parquet("/input/validation.parquet")
if any(name.startswith(("target", "label_")) for name in validation.columns):
    raise ValueError("validation inference input contains labels")
predictions, model, resources = train_predict(training, validation, settings["features"], settings["target"],
                                               settings["seed"], num_leaves=7)
predictions.to_parquet("/output/predictions.parquet", index=False)
model.save_model("/output/model.txt")
Path("/output/resources.json").write_text(json.dumps(resources, sort_keys=True, allow_nan=False), encoding="utf-8")
