"""検証済みの合成候補を隔離containerで学習する。"""

import sys
import hashlib
import pandas as pd

sys.path.insert(0, "/input")
from baseline import train_predict
from builder_candidate import validate_candidate

source = open("/input/candidate.py", "rb").read()
if len(sys.argv) != 2 or hashlib.sha256(source).hexdigest() != sys.argv[1]:
    raise ValueError("candidate source hash does not match the frozen artifact")
settings = validate_candidate(source)
namespace = {}
exec(compile(source, "/input/candidate.py", "exec"), namespace)
if namespace["model_parameters"]() != settings:
    raise ValueError("candidate execution differs from validated settings")
training = pd.read_csv("/input/training.csv")
validation = pd.read_csv("/input/validation.csv")
if any(name.startswith("target") or name.startswith("label_") for name in validation.columns):
    raise ValueError("validation input contains labels")
predictions, model, _ = train_predict(training, validation, ["feature_a", "feature_b"],
                                      "target_jupiter_60", 7, **settings)
model.save_model("/output/model.txt")
predictions.to_csv("/output/predictions.csv", index=False)
