"""保存済み隔離 package job を再照合して候補に結び付ける。"""

import hashlib
import json
from pathlib import Path
import sqlite3
import stat

from deployment.provenance import CandidatePackages
from evaluation.candidate import inference_spec
from evaluation.holdout import COMPONENTS, freeze_candidate
from orchestrator.container_runner import execute
from orchestrator.real_candidate_package_probe import ROOT, TRAINING_IMAGE, WORKER, _regular, _validate_package_report
from registry.store import Registry, _identifier, _now


MODULES = ("deployment/__init__.py", "deployment/package.py", "deployment/predict.py", "evaluation/__init__.py",
           "evaluation/candidate.py", "evaluation/holdout.py", "registry/__init__.py", "registry/store.py")
# 凍結済み package job が使った 6b31588 の holdout.py。COMPONENTS と候補 ID の計算は現行と同じ。
# この入力だけを受け付け、実ファイルのハッシュは既存の job 指紋で照合する。
_FROZEN_HOLDOUT_SHA256 = "11a9c9fbf9779ee2aebac04737aecf4304cc57273f927010f12ce1014cb6406c"


def _hash(content):
    return hashlib.sha256(content).hexdigest()


def _directory(path):
    info = path.lstat()
    if (path.is_symlink() or not path.is_dir()
            or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)):
        raise ValueError("probe input or output directory is not normal")


def inspect_probe(candidate_id, contents, probe_directory):
    """成功済み job を再起動せず検証する。DBを書き換えられる相手からは保護しない。"""
    if not isinstance(contents, dict) or set(contents) != COMPONENTS or any(not isinstance(value, bytes) for value in contents.values()):
        raise ValueError("candidate components are incomplete")
    if freeze_candidate({name: _hash(content) for name, content in contents.items()}) != candidate_id:
        raise ValueError("candidate components do not match candidate ID")
    features, runtime = inference_spec(contents, check_runtime=False)
    root = Path(probe_directory).resolve(strict=True)
    inputs, outputs = root / "package-input", root / "package-output"
    _directory(root)
    _directory(inputs)
    _directory(outputs)
    expected = {"worker.py": WORKER.encode(),
                "settings.json": json.dumps({"candidate_id": candidate_id}, sort_keys=True).encode(),
                **{"components/" + name: content for name, content in contents.items()}}
    expected.update({name: (ROOT / name).read_bytes() for name in MODULES})
    found = set()
    for path in inputs.rglob("*"):
        relative = path.relative_to(inputs).as_posix()
        if path.is_dir():
            _directory(path)
        elif not _regular(path) or relative not in expected:
            raise ValueError("package probe input differs from candidate or trusted code")
        else:
            content = path.read_bytes()
            if content != expected[relative] and not (
                    relative == "evaluation/holdout.py" and _hash(content) == _FROZEN_HOLDOUT_SHA256):
                raise ValueError("package probe input differs from candidate or trusted code")
            found.add(relative)
    if found != set(expected):
        raise ValueError("package probe input is incomplete")
    package_path, report_path = outputs / "candidate.pkl", outputs / "package.json"
    if ({path.name for path in outputs.iterdir()} != {package_path.name, report_path.name}
            or not _regular(package_path) or not _regular(report_path)):
        raise ValueError("package probe output is missing or unexpected")
    payload = package_path.read_bytes()
    report = json.loads(report_path.read_text(encoding="utf-8"))
    _validate_package_report(report, candidate_id, payload, contents["model"], features, runtime)
    database = root / "registry.sqlite"
    if database.is_symlink() or not database.is_file():
        raise ValueError("package probe registry is unavailable")
    source = Registry.__new__(Registry)
    source.connection = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=30, isolation_level=None)
    try:
        source.connection.execute("BEGIN")
        trial = source.get_trial("package-probe")
        attempt = source.get_attempt("package")
        if (trial["state"] != "succeeded" or trial["definition"].get("candidate_id") != candidate_id
                or trial["definition"].get("training_image") != TRAINING_IMAGE
                or attempt["trial_id"] != "package-probe" or attempt["stage"] != "package"
                or attempt["status"] != "succeeded"):
            raise ValueError("package probe trial or job is not the expected completed run")
        for artifact_id, kind, path in (("package", "package", package_path), ("package-report", "report", report_path)):
            artifact = source.get_artifact(artifact_id)
            if (artifact["trial_id"] != "package-probe" or artifact["kind"] != kind
                    or artifact["visibility"] != "research" or Path(artifact["path"]).resolve(strict=True) != path
                    or not source.verify_artifact(artifact_id)):
                raise ValueError("package probe artifact is inconsistent")
        result = execute(source, "package", TRAINING_IMAGE, inputs, outputs, ["python", "/input/worker.py"],
                         1, 4096, 120, trusted_image_ids=[TRAINING_IMAGE])
        if result["exit_code"] != 0 or result["timed_out"]:
            raise ValueError("package probe job did not succeed")
        if package_path.read_bytes() != payload or json.loads(report_path.read_text(encoding="utf-8")) != report:
            raise ValueError("package probe output changed during verification")
        return {"package_path": str(package_path), "package_sha256": _hash(payload),
                "probe_directory": str(root), "spec_sha256": result["spec_sha256"]}
    finally:
        source.close()


def bind(registry, candidate_id, probe_directory, artifact_id, trial_id):
    """検証済みの隔離 job を候補と結び付ける。実際の提出は行わない。"""
    _identifier(artifact_id, "artifact_id")
    _identifier(trial_id, "trial_id")
    packages = CandidatePackages(registry)
    contents = packages.candidates.read(candidate_id)
    rows = registry.connection.execute(
        "SELECT DISTINCT a.trial_id FROM candidate_files f JOIN artifacts a ON a.artifact_id = f.artifact_id WHERE f.candidate_id = ?",
        (candidate_id,),
    ).fetchall()
    if rows != [(trial_id,)]:
        raise ValueError("candidate components do not belong to the requested trial")
    evidence = inspect_probe(candidate_id, contents, probe_directory)
    registry.register_artifact(artifact_id, trial_id, "submission_package", evidence["package_path"], "research")
    artifact = registry.get_artifact(artifact_id)
    if artifact["sha256"] != evidence["package_sha256"] or not registry.verify_artifact(artifact_id):
        raise ValueError("package artifact hash mismatch")
    if packages.candidates.read(candidate_id) != contents:
        raise ValueError("candidate changed during package verification")
    repeated = inspect_probe(candidate_id, contents, probe_directory)
    if repeated != evidence:
        raise ValueError("package probe changed during verification")
    registry.connection.execute("BEGIN IMMEDIATE")
    try:
        key = (candidate_id, evidence["package_sha256"])
        existing = registry.connection.execute("SELECT artifact_id FROM candidate_packages WHERE candidate_id = ? AND sha256 = ?", key).fetchone()
        if existing is not None and existing[0] != artifact_id:
            raise ValueError("package already has a different artifact binding")
        registry.connection.execute("INSERT OR IGNORE INTO candidate_packages VALUES (?, ?, ?, ?)",
                                    (candidate_id, artifact_id, evidence["package_sha256"], _now()))
        origin = registry.connection.execute("SELECT origin FROM candidate_package_origins WHERE candidate_id = ? AND sha256 = ?", key).fetchone()
        if origin is not None and origin != ("probe",):
            raise ValueError("package already has a different origin")
        registry.connection.execute("INSERT OR IGNORE INTO candidate_package_origins VALUES (?, ?, 'probe')", key)
        prior = registry.connection.execute("SELECT probe_directory, spec_sha256 FROM candidate_package_probes "
                                            "WHERE candidate_id = ? AND sha256 = ?", key).fetchone()
        if prior is not None and prior != (evidence["probe_directory"], evidence["spec_sha256"]):
            raise ValueError("package already has different probe evidence")
        registry.connection.execute("INSERT OR IGNORE INTO candidate_package_probes VALUES (?, ?, ?, ?, ?)",
                                    (*key, evidence["probe_directory"], evidence["spec_sha256"], _now()))
        registry.connection.execute("COMMIT")
    except Exception:
        registry.connection.execute("ROLLBACK")
        raise
    return evidence["package_sha256"]
