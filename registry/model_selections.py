"""研究の選出結果とライブ採用の履歴を保存する。"""

import hashlib
import json

from registry.store import _identifier, _json, _now


_COLUMNS = "event_id, role, scope, previous_event_id, evidence, created_at, sha256"


def _scope(role, scope):
    if role not in ("research_winner", "live_champion"):
        raise ValueError("unknown model selection role")
    _identifier(scope, "scope")


def _event_sha256(event):
    return hashlib.sha256(_json(event).encode("utf-8")).hexdigest()


def _read_event(row):
    event_id, role, scope, previous, encoded, created_at, digest = row
    event = {"event_id": event_id, "role": role, "scope": scope, "previous_event_id": previous,
             "evidence": json.loads(encoded), "created_at": created_at}
    if _event_sha256(event) != digest:
        raise ValueError("model selection event hash mismatch")
    return {**event, "sha256": digest}


class ModelSelections:
    def __init__(self, registry):
        self.connection = registry.connection
        self.connection.executescript("""
            CREATE TABLE IF NOT EXISTS model_selection_events (
                sequence INTEGER PRIMARY KEY,
                event_id TEXT NOT NULL UNIQUE,
                role TEXT NOT NULL CHECK (role IN ('research_winner', 'live_champion')),
                scope TEXT NOT NULL,
                previous_event_id TEXT REFERENCES model_selection_events(event_id),
                evidence TEXT NOT NULL,
                created_at TEXT NOT NULL,
                sha256 TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS model_selection_scope
                ON model_selection_events(role, scope, sequence);
            CREATE TABLE IF NOT EXISTS live_selection_authorities (
                model_id TEXT PRIMARY KEY NOT NULL,
                public_key TEXT NOT NULL
            );
        """)

    def get_event(self, event_id):
        _identifier(event_id, "event_id")
        row = self.connection.execute(
            f"SELECT {_COLUMNS} FROM model_selection_events WHERE event_id = ?", (event_id,)
        ).fetchone()
        return None if row is None else _read_event(row)

    def current(self, role, scope):
        _scope(role, scope)
        row = self.connection.execute(
            f"SELECT {_COLUMNS} FROM model_selection_events WHERE role = ? AND scope = ? ORDER BY sequence DESC LIMIT 1",
            (role, scope),
        ).fetchone()
        return None if row is None else _read_event(row)

    def history(self, role, scope):
        _scope(role, scope)
        rows = self.connection.execute(
            f"SELECT {_COLUMNS} FROM model_selection_events WHERE role = ? AND scope = ? ORDER BY sequence",
            (role, scope),
        )
        return [_read_event(row) for row in rows]

    def _append(self, role, scope, event_id, expected_previous, evidence):
        """根拠を検証した呼び出し元のトランザクションで選出を記録する。"""
        if not self.connection.in_transaction:
            raise RuntimeError("model selection requires an active transaction")
        _scope(role, scope)
        _identifier(event_id, "event_id")
        if expected_previous is not None:
            _identifier(expected_previous, "previous_event_id")
        if not isinstance(evidence, dict) or not evidence:
            raise ValueError("model selection evidence must be a non-empty object")
        statement = {"role": role, "scope": scope, "event_id": event_id,
                     "previous_event_id": expected_previous, "evidence": evidence}
        existing = self.get_event(event_id)
        if existing is not None:
            if _json({key: existing[key] for key in statement}) != _json(statement):
                raise ValueError("model selection event ID already has different content")
            return existing
        current = self.current(role, scope)
        if (None if current is None else current["event_id"]) != expected_previous:
            raise ValueError("previous model selection event differs from the current selection")
        event = {**statement, "created_at": _now()}
        digest = _event_sha256(event)
        self.connection.execute(
            "INSERT INTO model_selection_events (event_id, role, scope, previous_event_id, evidence, created_at, sha256) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (event_id, role, scope, expected_previous, _json(evidence), event["created_at"], digest),
        )
        return {**event, "sha256": digest}
