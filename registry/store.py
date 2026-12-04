"""SQLiteに試行、状態変更、成果物を記録する。"""

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3


TRANSITIONS = {
    "planned": {"running", "invalid", "cancelled"},
    "running": {"succeeded", "failed", "interrupted", "rejected"},
    "failed": {"running"},
    "interrupted": {"running", "cancelled"},
    "invalid": set(), "cancelled": set(), "rejected": set(), "succeeded": set(),
}


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _now():
    return datetime.now(timezone.utc).isoformat()


def _identifier(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


class Registry:
    def __init__(self, path):
        self.connection = sqlite3.connect(path, timeout=30, isolation_level=None)
        self.connection.execute("PRAGMA foreign_keys = ON")
        self.connection.executescript("""
            CREATE TABLE IF NOT EXISTS trials (
                trial_id TEXT PRIMARY KEY, definition TEXT NOT NULL,
                state TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS events (
                event_key TEXT PRIMARY KEY, trial_id TEXT NOT NULL REFERENCES trials(trial_id),
                old_state TEXT, new_state TEXT NOT NULL, details TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS artifacts (
                artifact_id TEXT PRIMARY KEY, trial_id TEXT NOT NULL REFERENCES trials(trial_id),
                kind TEXT NOT NULL, path TEXT NOT NULL, sha256 TEXT NOT NULL,
                size_bytes INTEGER NOT NULL, visibility TEXT NOT NULL, created_at TEXT NOT NULL
            );
        """)

    def close(self):
        self.connection.close()

    def register_trial(self, trial_id, definition):
        _identifier(trial_id, "trial_id")
        if not isinstance(definition, dict) or not definition:
            raise ValueError("definition must be a non-empty object")
        encoded = _json(definition)
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            existing = self.connection.execute("SELECT definition FROM trials WHERE trial_id = ?", (trial_id,)).fetchone()
            if existing:
                if existing[0] != encoded:
                    raise ValueError("trial ID already has a different definition")
            else:
                now = _now()
                self.connection.execute("INSERT INTO trials VALUES (?, ?, ?, ?)", (trial_id, encoded, "planned", now))
                self.connection.execute("INSERT INTO events VALUES (?, ?, ?, ?, ?, ?)",
                                        ("create:" + trial_id, trial_id, None, "planned", encoded, now))
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise

    def transition(self, trial_id, event_key, new_state, details):
        _identifier(trial_id, "trial_id")
        _identifier(event_key, "event_key")
        if event_key.startswith("create:"):
            raise ValueError("event key uses a reserved prefix")
        if new_state not in TRANSITIONS or not isinstance(details, dict):
            raise ValueError("invalid state or event details")
        encoded = _json(details)
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            existing = self.connection.execute(
                "SELECT trial_id, new_state, details FROM events WHERE event_key = ?", (event_key,)
            ).fetchone()
            if existing:
                if existing != (trial_id, new_state, encoded):
                    raise ValueError("event key already has different content")
            else:
                row = self.connection.execute("SELECT state FROM trials WHERE trial_id = ?", (trial_id,)).fetchone()
                if row is None:
                    raise ValueError("unknown trial")
                old_state = row[0]
                if new_state not in TRANSITIONS[old_state]:
                    raise ValueError(f"invalid transition: {old_state} -> {new_state}")
                self.connection.execute("INSERT INTO events VALUES (?, ?, ?, ?, ?, ?)",
                                        (event_key, trial_id, old_state, new_state, encoded, _now()))
                self.connection.execute("UPDATE trials SET state = ? WHERE trial_id = ?", (new_state, trial_id))
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise

    def get_trial(self, trial_id):
        row = self.connection.execute("SELECT definition, state, created_at FROM trials WHERE trial_id = ?", (trial_id,)).fetchone()
        if row is None:
            raise ValueError("unknown trial")
        return {"trial_id": trial_id, "definition": json.loads(row[0]), "state": row[1], "created_at": row[2]}

    def events(self, trial_id):
        rows = self.connection.execute("SELECT event_key, old_state, new_state, details, created_at FROM events WHERE trial_id = ? ORDER BY rowid", (trial_id,))
        return [{"event_key": key, "old_state": old, "new_state": new, "details": json.loads(details), "created_at": created}
                for key, old, new, details, created in rows]

    def register_artifact(self, artifact_id, trial_id, kind, path, visibility):
        for value, name in ((artifact_id, "artifact_id"), (trial_id, "trial_id"), (kind, "kind")):
            _identifier(value, name)
        if visibility not in ("research", "protected"):
            raise ValueError("invalid visibility")
        path = Path(path).resolve(strict=True)
        digest = hashlib.sha256()
        size = 0
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
                size += len(block)
        content = (trial_id, kind, str(path), digest.hexdigest(), size, visibility)
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            existing = self.connection.execute(
                "SELECT trial_id, kind, path, sha256, size_bytes, visibility FROM artifacts WHERE artifact_id = ?",
                (artifact_id,),
            ).fetchone()
            if existing:
                if existing != content:
                    raise ValueError("artifact ID already has different content")
            else:
                self.connection.execute("INSERT INTO artifacts VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                                        (artifact_id, *content, _now()))
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise

    def verify_artifact(self, artifact_id):
        row = self.connection.execute("SELECT path, sha256, size_bytes FROM artifacts WHERE artifact_id = ?", (artifact_id,)).fetchone()
        if row is None:
            raise ValueError("unknown artifact")
        digest = hashlib.sha256()
        size = 0
        try:
            with Path(row[0]).open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(block)
                    size += len(block)
        except OSError:
            return False
        return size == row[2] and digest.hexdigest() == row[1]
