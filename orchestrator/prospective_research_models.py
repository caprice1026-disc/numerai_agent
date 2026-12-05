"""保存済みの15葉と7葉のモデルを、採点を再実行せず来歴照合する。"""

from contextlib import closing, contextmanager
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import stat

from orchestrator.container_runner import SUPERVISOR, _input_digest
from orchestrator.real_research_comparison import META_SHA, ROOT, TARGET, TRAIN_SHA, TRIAL as CANDIDATE_TRIAL
from orchestrator.real_research_probe import TRIAL as BASELINE_TRIAL
from registry.store import Registry, _json


SHARED_INPUTS = ("training.parquet", "validation.parquet", "settings.json", "baseline.py")
BASELINE_CODE = {"orchestrator/real_research_probe.py", "orchestrator/real_research_worker.py", "models/baseline.py",
                 "contracts/dataset.py", "evaluation/scorer.py", "orchestrator/container_runner.py", "requirements.lock"}
CANDIDATE_CODE = {"orchestrator/real_research_comparison.py", "orchestrator/container_runner.py", "orchestrator/budget.py",
                  "registry/store.py", "registry/artifacts.py", "evaluation/scorer.py"}
TRAINING_RANGE = ["2003-01-01", "2003-06-30"]
VALIDATION_RANGE = ["2004-01-01", "2004-03-31"]
QUALIFICATION = "exposed retrospective comparison; not a holdout or point-in-time backtest"


def _regular(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)):
        raise ValueError(f"expected a regular saved artifact: {path.name}")
    return path


def _file_sha256(path):
    digest = hashlib.sha256()
    with _regular(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


@contextmanager
def _read_registry(directory):
    database = _regular(directory / "registry.sqlite").as_uri() + "?mode=ro"
    registry = Registry.__new__(Registry)
    registry.connection = sqlite3.connect(database, uri=True, timeout=30, isolation_level=None)
    with closing(registry):
        registry.connection.execute("BEGIN")
        yield registry


def _verify_code(hashes, names):
    if (not isinstance(hashes, dict) or set(hashes) != names
            or any(_file_sha256(ROOT / name) != digest for name, digest in hashes.items())):
        raise ValueError("saved research code differs from the current fixed source")


def _inputs(directory, worker):
    path = directory / "input"
    names = (*SHARED_INPUTS, "worker.py")
    if path.resolve(strict=True) != path or {entry.name for entry in path.iterdir()} != set(names):
        raise ValueError("saved research input inventory differs")
    hashes = {name: _file_sha256(path / name) for name in names}
    if (hashes["worker.py"] != _file_sha256(ROOT / worker)
            or hashes["baseline.py"] != _file_sha256(ROOT / "models/baseline.py")):
        raise ValueError("saved research worker or training code differs")
    return hashes


def _completed_job(registry, directory, trial_id, role, image_id, report_id):
    attempt_id = f"{role}-job"
    attempt = registry.get_attempt(attempt_id)
    inputs, outputs = directory / "input", directory / "output"
    if outputs.resolve(strict=True) != outputs:
        raise ValueError("saved research output is not at the recorded location")
    spec = {"runner_spec_version": 6, "image": image_id, "input": str(inputs), "input_sha256": _input_digest(inputs),
            "output": str(outputs), "command": ["python", "/input/worker.py"], "cpu": 1, "memory_mb": 4096,
            "timeout_seconds": 120, "enforce_deadline": True, "supervisor_sha256": hashlib.sha256(SUPERVISOR.encode()).hexdigest()}
    fingerprint = hashlib.sha256(_json(spec).encode()).hexdigest()
    result = {"exit_code": 0, "spec_sha256": fingerprint, "timed_out": False}
    completion = registry.events(trial_id)[-1:]
    if (attempt["trial_id"] != trial_id or attempt["idempotency_key"] != attempt_id or attempt["stage"] != "train"
            or attempt["status"] != "succeeded" or not attempt["ended_at"] or _json(attempt["result"]) != _json(result)
            or not completion or completion[0]["event_key"] != f"{role}-complete" or completion[0]["new_state"] != "succeeded"
            or completion[0]["details"] != {"report_artifact": report_id}):
        raise ValueError("saved research job is not the expected completed execution")
    return result


def _artifact(registry, root, trial_id, artifact_id, output):
    item = registry.get_artifact(artifact_id)
    digest = item["sha256"]
    if (item["trial_id"], item["kind"], item["visibility"]) != (trial_id, "research_probe", "research"):
        raise ValueError("saved artifact is not registered to the expected research trial")
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("saved research artifact digest is invalid")
    stored = root / "artifacts" / digest
    if Path(item["path"]) != stored or stored.parent.resolve(strict=True) != stored.parent:
        raise ValueError("saved research artifact is outside its expected location")
    _regular(stored)
    if not registry.verify_artifact(artifact_id):
        raise ValueError("saved research artifact differs from the registered content")
    content = _regular(output).read_bytes()
    if len(content) != item["size_bytes"] or hashlib.sha256(content).hexdigest() != digest:
        raise ValueError("saved research output differs from its artifact")
    return content, digest


def _arm(registry, directory, trial, role, leaves, input_hashes, features, image_id):
    trial_id = trial["trial_id"]
    baseline = role == "baseline"
    model_name = "model-1.txt" if baseline else "model.txt"
    prediction_name = "predictions-1.parquet" if baseline else "predictions.parquet"
    report_id = "report.json" if baseline else "report"
    job = _completed_job(registry, directory, trial_id, role, image_id, report_id)
    model, model_sha = _artifact(registry, directory, trial_id, model_name if baseline else "candidate-model",
                                 directory / "output" / model_name)
    _, prediction_sha = _artifact(registry, directory, trial_id, prediction_name if baseline else "candidate-predictions",
                                   directory / "output" / prediction_name)
    report_bytes, report_sha = _artifact(registry, directory, trial_id, report_id, directory / "report.json")
    report = json.loads(report_bytes)
    resources = json.loads(_regular(directory / "output/resources.json").read_bytes())
    entries = resources if baseline else [resources]
    method = {"objective": "regression", "learning_rate": 0.05, "num_leaves": leaves, "min_data_in_leaf": 20,
              "verbosity": -1, "num_threads": 1, "seed": 7, "deterministic": True, "force_col_wise": True}
    if (report.get("job") != job or report.get("qualification") != trial["definition"]["purpose"]
            or report.get("resources") != resources or not isinstance(entries, list) or len(entries) != (2 if baseline else 1)
            or any(item.get("parameters") != method or item.get("num_boost_round") != 50
                   or item.get("features") != features or item.get("target") != TARGET for item in entries)):
        raise ValueError("saved research report or method settings differ")
    if baseline:
        for name, expected in (("model-2.txt", model_sha), ("predictions-2.parquet", prediction_sha)):
            if _artifact(registry, directory, trial_id, name, directory / "output" / name)[1] != expected:
                raise ValueError("saved baseline repetition differs")
    definition = trial["definition"]
    record = {"trial_id": trial_id, "definition": {key: value for key, value in definition.items() if key != "source_directory"},
              "definition_sha256": hashlib.sha256(_json(definition).encode()).hexdigest(), "job": job,
              "worker_sha256": input_hashes["worker.py"], "model_sha256": model_sha, "predictions_sha256": prediction_sha,
              "report_sha256": report_sha, "parameters": method, "num_boost_round": 50}
    return model, record, report


def verified_models(comparison_directory, image_id) -> dict:
    """固定入力が一致する実研究ペアのモデルと保存済みの来歴を返す。"""
    if not isinstance(image_id, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
        raise ValueError("research pair requires a fixed image ID")
    root = Path(comparison_directory).resolve(strict=True)
    with _read_registry(root) as registry:
        candidate_trial = registry.get_trial(CANDIDATE_TRIAL)
        definition = candidate_trial["definition"]
        common = {"image_id": image_id, "train_snapshot_sha256": TRAIN_SHA, "feature_metadata_sha256": META_SHA}
        expected = {**common, "purpose": QUALIFICATION, "hypothesis": "smaller trees may reduce overfitting",
                    "baseline_num_leaves": 15, "candidate_num_leaves": 7}
        if candidate_trial["state"] != "succeeded" or any(definition.get(key) != value for key, value in expected.items()):
            raise ValueError("comparison is not the expected completed trial")
        source_path = Path(definition["source_directory"])
        source = source_path.resolve(strict=True)
        if source != source_path or source == root or source.parent != root.parent:
            raise ValueError("baseline must be the sibling run recorded by the comparison")
        with _read_registry(source) as baseline_registry:
            baseline_trial = baseline_registry.get_trial(BASELINE_TRIAL)
            before = baseline_trial["definition"]
            baseline_expected = {**common, "purpose": "exposed retrospective technical probe; not a holdout or point-in-time backtest",
                                 "training_range": TRAINING_RANGE, "validation_range": VALIDATION_RANGE,
                                 "target": TARGET, "seed": 7, "repetitions": 2}
            if baseline_trial["state"] != "succeeded" or any(before.get(key) != value for key, value in baseline_expected.items()):
                raise ValueError("baseline is not the expected completed trial")
            _verify_code(before.get("code_sha256"), BASELINE_CODE)
            baseline_inputs = _inputs(source, "orchestrator/real_research_worker.py")
            candidate_inputs = _inputs(root, "orchestrator/real_research_candidate_worker.py")
            shared = {name: baseline_inputs[name] for name in SHARED_INPUTS}
            if any(candidate_inputs[name] != digest for name, digest in shared.items()):
                raise ValueError("candidate did not use the same frozen research inputs as baseline")
            if definition.get("candidate_worker_sha256") != candidate_inputs["worker.py"]:
                raise ValueError("candidate worker differs from the comparison definition")
            if "controller_code_sha256" in definition:
                _verify_code(definition["controller_code_sha256"], CANDIDATE_CODE)
                if definition.get("input_sha256") != shared:
                    raise ValueError("comparison input hashes differ from the frozen definition")
                controller_status = "recorded and matched"
            else:
                if definition.get("scorer_sha256") != before["code_sha256"]["evaluation/scorer.py"]:
                    raise ValueError("legacy comparison scorer does not match the baseline")
                controller_status = "not recorded at trial start"

            feature_metadata = ROOT / "data/metadata/features.json"
            if (_file_sha256(feature_metadata) != META_SHA
                    or _file_sha256(ROOT / "data/metadata/train-row-group-0.parquet") != TRAIN_SHA):
                raise ValueError("saved source snapshot or feature metadata differs")
            settings = json.loads(_regular(source / "input/settings.json").read_bytes())
            features = settings["features"]
            small = json.loads(feature_metadata.read_bytes())["feature_sets"]["small"]
            if (settings != {"features": features, "target": TARGET, "seed": 7} or not isinstance(features, list)
                    or any(not isinstance(name, str) or not name.startswith("feature_") for name in features)
                    or len(features) != 100 or len(set(features)) != len(features)
                    or set(features) != set(small) - {"feature_country"}):
                raise ValueError("ordered feature settings differ from the frozen small set")

            baseline, baseline_record, baseline_report = _arm(baseline_registry, source, baseline_trial, "baseline", 15,
                                                               baseline_inputs, features, image_id)
            candidate, candidate_record, candidate_report = _arm(registry, root, candidate_trial, "candidate", 7,
                                                                  candidate_inputs, features, image_id)
            for field in ("job", "model_sha256", "predictions_sha256", "report_sha256"):
                key = "source_job" if field == "job" else f"baseline_{field}"
                if definition.get(key) != baseline_record[field]:
                    raise ValueError("comparison does not bind the verified baseline")
            for artifact_id, path, field in (("baseline-model", "model-1.txt", "model_sha256"),
                                             ("baseline-predictions", "predictions-1.parquet", "predictions_sha256")):
                if _artifact(registry, root, CANDIDATE_TRIAL, artifact_id, source / "output" / path)[1] != baseline_record[field]:
                    raise ValueError("comparison baseline copy differs from the original")
            row_fields = ("training_rows", "validation_rows")
            if (any(type(baseline_report.get(key)) is not int or baseline_report[key] <= 0
                    or candidate_report.get(key) != baseline_report[key] for key in row_fields)
                    or candidate_report.get("hypothesis") != definition["hypothesis"]
                    or candidate_report["metrics"]["key_sha256"] != baseline_report["metrics"]["key_sha256"]):
                raise ValueError("saved reports do not describe the same research sample")
            provenance = {"version": 1, "qualification": QUALIFICATION, "hypothesis": definition["hypothesis"], **common,
                          "target": TARGET, "seed": 7, "training_range": TRAINING_RANGE, "validation_range": VALIDATION_RANGE,
                          **{name: baseline_report[name] for name in row_fields}, "shared_input_sha256": shared,
                          "controller_status": controller_status, "baseline": baseline_record, "candidate": candidate_record}
            return {"features": features, "candidate": candidate, "baseline": baseline, "provenance": provenance}
