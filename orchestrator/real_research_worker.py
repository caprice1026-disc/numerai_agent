"""固定された既露出データで baseline を２回訓練する Docker worker。"""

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
resources = []
for index in (1, 2):
    predictions, model, usage = train_predict(training, validation, settings["features"], settings["target"], settings["seed"])
    predictions.to_parquet(f"/output/predictions-{index}.parquet", index=False)
    model.save_model(f"/output/model-{index}.txt")
    resources.append(usage)
Path("/output/resources.json").write_text(json.dumps(resources, sort_keys=True, allow_nan=False), encoding="utf-8")
