"""合成候補と新規 Reviewer を接続する実行例。"""

import argparse
import hashlib
import json
from pathlib import Path
import sys

import cloudpickle
import lightgbm
import numpy as np
import pandas as pd

from deployment import package, predict
from evaluation.candidate import CandidateFiles
from evaluation.holdout import HoldoutLedger
from models.baseline import train_predict
from orchestrator.candidate_review import run
from registry.store import Registry


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    args = parser.parse_args()
    root = Path(args.directory).absolute()
    root.mkdir(parents=False, exist_ok=False)
    workspaces = root / "workspaces"
    workspaces.mkdir()
    registry = Registry(root / "registry.sqlite")
    try:
        registry.register_trial("synthetic-review", {"synthetic": True, "purpose": "candidate-review-probe"})
        HoldoutLedger(registry)
        data = pd.DataFrame({"date": ["2020-01-01"] * 80, "numerai_ticker": [f"s{i}" for i in range(80)],
                             "feature_a": np.arange(80), "feature_b": np.arange(80)[::-1],
                             "target_jupiter_60": np.arange(80) / 79})
        validation = data.drop(columns="target_jupiter_60").copy()
        validation["date"] = "2020-02-01"
        _, model, _ = train_predict(data, validation, ["feature_a", "feature_b"], "target_jupiter_60", 7)
        runtime = {"python": f"{sys.version_info.major}.{sys.version_info.minor}", "lightgbm": lightgbm.__version__,
                   "cloudpickle": cloudpickle.__version__, "package_sha256": hashlib.sha256(Path(package.__file__).read_bytes()).hexdigest()}
        contents = {"model": model.model_to_string().encode("utf-8"), "inference_code": Path(predict.__file__).read_bytes(),
                    "features": json.dumps({"features": ["feature_a", "feature_b"], "missing_features": []}).encode(),
                    "dependencies": json.dumps(runtime).encode(),
                    **{name: b'{"mode":"none"}' for name in ("preprocessing", "neutralization", "ensemble")}}
        artifacts = {}
        for name, content in contents.items():
            path = root / name
            path.write_bytes(content)
            registry.register_artifact(name, "synthetic-review", name, path, "research")
            artifacts[name] = name
        candidate_id = CandidateFiles(registry).register(artifacts)
        record = run(registry, candidate_id, workspaces)
        print(json.dumps({"candidate_id": candidate_id, "decision": record["response"]["decision"],
                          "thread_id": record["thread_id"], "observed_tokens": record["usage"]["total_tokens"],
                          "approved_for_promotion": record["approved_for_promotion"]}, ensure_ascii=False))
    finally:
        registry.close()


if __name__ == "__main__":
    main()
