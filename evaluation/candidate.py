"""候補の識別子を登録済み成果物の実体に結び付ける。"""

import hashlib
import json
from pathlib import Path

from evaluation.holdout import COMPONENTS, freeze_candidate
from registry.store import _json, _now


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
