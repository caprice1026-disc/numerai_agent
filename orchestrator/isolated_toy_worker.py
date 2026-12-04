"""合成試験用。検証targetは入力に含まれない。"""

from pathlib import Path
import sys

import pandas as pd

sys.path.insert(0, "/input")
from baseline import train_predict

training = pd.read_csv("/input/training.csv")
validation = pd.read_csv("/input/validation.csv")
if any(name.startswith("target") or name.startswith("label_") for name in validation.columns):
    raise ValueError("validation input contains labels")
predictions, model, _ = train_predict(training, validation, ["feature_a", "feature_b"], "target_jupiter_60", 7)
model.save_model("/output/model.txt")
predictions.to_csv("/output/predictions.csv", index=False)
