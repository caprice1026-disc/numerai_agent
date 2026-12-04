"""固定snapshotからNumerai互換のモデルとlive予測を作る。"""

import hashlib
import json
from pathlib import Path
import sys

import pandas as pd

sys.path.insert(0, "/input")
from baseline import train_predict
from deployment.package import package_model
from deployment.predict import make_predict

settings = json.loads(Path("/input/settings.json").read_text(encoding="utf-8"))
training = pd.read_parquet("/input/training.parquet")
live = pd.read_parquet("/input/live.parquet")
if any(name.startswith("target") or name.startswith("label_") for name in live.columns):
    raise ValueError("live input contains a label")
_, model, resources = train_predict(training, live, settings["features"], "target_jupiter_60", settings["seed"])
model_path = Path("/output/model.txt")
model.save_model(str(model_path))
digest = hashlib.sha256(model_path.read_bytes()).hexdigest()
package = package_model(model_path, digest, settings["features"], [], "/output/predict.pkl",
                        {"python": "3.13", "lightgbm": "4.5.0", "cloudpickle": "3.1.2"})
ranked = make_predict(model, settings["features"], [])(live.set_index("numerai_ticker"), None)
ranked.to_csv("/output/expected.csv")
Path("/output/training.json").write_text(json.dumps({"package": package, "resources": resources}, allow_nan=False), encoding="utf-8")
