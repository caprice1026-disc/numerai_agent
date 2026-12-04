"""候補の識別子を登録済み成果物の実体に結び付ける。"""

import hashlib
import json
from pathlib import Path
import sys

from evaluation.holdout import COMPONENTS, freeze_candidate
from registry.store import _json, _now


def inference_spec(contents, *, check_runtime=True):
    """候補が現在の固定推論・パッケージ実装で扱える設定か検査する。"""
    import cloudpickle
    import lightgbm
    from deployment import package, predict

    try:
        features = json.loads(contents["features"])
        runtime = json.loads(contents["dependencies"])
        modes = [json.loads(contents[name]) for name in ("preprocessing", "neutralization", "ensemble")]
    except (UnicodeError, ValueError) as exc:
        raise ValueError("candidate settings are invalid JSON") from exc
    if modes != [{"mode": "none"}] * 3:
        raise ValueError("only candidates without additional transforms are supported")
    if not isinstance(features, dict) or set(features) != {"features", "missing_features"}:
        raise ValueError("candidate features are invalid")
    if not isinstance(runtime, dict) or set(runtime) != {"python", "lightgbm", "cloudpickle", "package_sha256"}:
        raise ValueError("candidate dependencies are invalid")
    if contents["inference_code"] != Path(predict.__file__).read_bytes():
        raise ValueError("inference code does not match candidate")
    if runtime["package_sha256"] != hashlib.sha256(Path(package.__file__).read_bytes()).hexdigest():
        raise ValueError("packaging code does not match candidate")
    versions = {"python": f"{sys.version_info.major}.{sys.version_info.minor}",
                "lightgbm": lightgbm.__version__, "cloudpickle": cloudpickle.__version__}
    requested = {name: runtime[name] for name in versions}
    if any(not isinstance(value, str) or not value for value in requested.values()):
        raise ValueError("candidate runtime versions are invalid")
    if check_runtime and requested != versions:
        raise ValueError("runtime does not match candidate")
    return features, requested


class CandidateFiles:
    def __init__(self, registry):
        self.connection = registry.connection
        self.connection.execute("""CREATE TABLE IF NOT EXISTS candidate_files (
            candidate_id TEXT NOT NULL REFERENCES holdout_candidates(candidate_id),
            component TEXT NOT NULL, artifact_id TEXT NOT NULL REFERENCES artifacts(artifact_id),
            PRIMARY KEY(candidate_id, component)
        )""")

    def _read(self, artifact_id, component):
        row = self.connection.execute(
            "SELECT kind, path, sha256, size_bytes, visibility FROM artifacts WHERE artifact_id = ?",
            (artifact_id,),
        ).fetchone()
        if row is None or row[0] != component or row[4] != "research":
            raise ValueError("candidate component is not a registered research artifact of the expected kind")
        try:
            content = Path(row[1]).read_bytes()
        except OSError as exc:
            raise ValueError("candidate component is unavailable") from exc
        if len(content) != row[3] or hashlib.sha256(content).hexdigest() != row[2]:
            raise ValueError("candidate component hash mismatch")
        return row[2], content

    def register(self, artifacts):
        if not isinstance(artifacts, dict) or set(artifacts) != COMPONENTS:
            raise ValueError("candidate must reference all required artifacts")
        if any(not isinstance(value, str) or not value for value in artifacts.values()):
            raise ValueError("artifact IDs must be non-empty strings")
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            hashes = {name: self._read(artifact_id, name)[0] for name, artifact_id in artifacts.items()}
            candidate_id = freeze_candidate(hashes)
            encoded = _json(hashes)
            self.connection.execute("INSERT OR IGNORE INTO holdout_candidates VALUES (?, ?, ?)",
                                    (candidate_id, encoded, _now()))
            row = self.connection.execute("SELECT components FROM holdout_candidates WHERE candidate_id = ?",
                                          (candidate_id,)).fetchone()
            if row is None or row[0] != encoded:
                raise ValueError("candidate hash collision")
            existing = dict(self.connection.execute(
                "SELECT component, artifact_id FROM candidate_files WHERE candidate_id = ?", (candidate_id,)))
            if existing and existing != artifacts:
                raise ValueError("candidate already has different artifact bindings")
            if not existing:
                self.connection.executemany("INSERT INTO candidate_files VALUES (?, ?, ?)",
                                            [(candidate_id, name, artifact_id) for name, artifact_id in artifacts.items()])
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise
        return candidate_id

    def read(self, candidate_id):
        row = self.connection.execute("SELECT components FROM holdout_candidates WHERE candidate_id = ?",
                                      (candidate_id,)).fetchone()
        if row is None:
            raise ValueError("unknown candidate")
        hashes = json.loads(row[0])
        if freeze_candidate(hashes) != candidate_id:
            raise ValueError("candidate hash mismatch")
        artifacts = dict(self.connection.execute(
            "SELECT component, artifact_id FROM candidate_files WHERE candidate_id = ?", (candidate_id,)))
        if set(artifacts) != COMPONENTS:
            raise ValueError("candidate has no complete artifact bindings")
        contents = {}
        for name, artifact_id in artifacts.items():
            digest, contents[name] = self._read(artifact_id, name)
            if digest != hashes[name]:
                raise ValueError("candidate binding hash mismatch")
        return contents
