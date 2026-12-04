"""研究公開artifactに紐付けたdigestとlessonを保持する。"""

import json

from registry.store import _identifier, _json, _now


class Memory:
    def __init__(self, registry):
        self.connection = registry.connection
        self.connection.executescript("""
            CREATE TABLE IF NOT EXISTS digests (
                digest_id TEXT PRIMARY KEY, trial_id TEXT NOT NULL REFERENCES trials(trial_id),
                artifact_id TEXT NOT NULL REFERENCES artifacts(artifact_id),
                summary TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS lessons (
                lesson_id TEXT NOT NULL, version INTEGER NOT NULL,
                summary TEXT NOT NULL, applicability TEXT NOT NULL,
                status TEXT NOT NULL, created_at TEXT NOT NULL,
                PRIMARY KEY (lesson_id, version)
            );
            CREATE TABLE IF NOT EXISTS lesson_evidence (
                lesson_id TEXT NOT NULL, version INTEGER NOT NULL,
                digest_id TEXT NOT NULL REFERENCES digests(digest_id),
                kind TEXT NOT NULL CHECK(kind IN ('evidence', 'counterexample')),
                PRIMARY KEY (lesson_id, version, digest_id, kind),
                FOREIGN KEY (lesson_id, version) REFERENCES lessons(lesson_id, version)
            );
        """)

    def add_digest(self, digest_id, trial_id, artifact_id, summary):
        for value, name in ((digest_id, "digest_id"), (trial_id, "trial_id"),
                            (artifact_id, "artifact_id"), (summary, "summary")):
            _identifier(value, name)
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            artifact = self.connection.execute("SELECT trial_id, visibility FROM artifacts WHERE artifact_id = ?", (artifact_id,)).fetchone()
            if artifact != (trial_id, "research"):
                raise ValueError("digest requires an artifact of this trial with research visibility")
            content = (trial_id, artifact_id, summary)
            existing = self.connection.execute("SELECT trial_id, artifact_id, summary FROM digests WHERE digest_id = ?", (digest_id,)).fetchone()
            if existing:
                if existing != content:
                    raise ValueError("digest ID already has different content")
            else:
                self.connection.execute("INSERT INTO digests VALUES (?, ?, ?, ?, ?)", (digest_id, *content, _now()))
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise

    def add_lesson(self, lesson_id, version, summary, applicability, evidence, counterexamples, status):
        _identifier(lesson_id, "lesson_id")
        _identifier(summary, "summary")
        if type(version) is not int or version <= 0 or status not in ("tentative", "replicated", "contradicted", "invalidated", "archived"):
            raise ValueError("invalid lesson version or status")
        if not isinstance(applicability, dict) or not applicability:
            raise ValueError("applicability must be a non-empty object")
        for values in (evidence, counterexamples):
            if (not isinstance(values, list) or any(not isinstance(value, str) or not value.strip() for value in values)
                    or len(set(values)) != len(values)):
                raise ValueError("evidence lists must contain unique digest IDs")
        if not evidence:
            raise ValueError("lesson requires evidence")
        encoded = _json(applicability)
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            existing = self.connection.execute(
                "SELECT summary, applicability, status FROM lessons WHERE lesson_id = ? AND version = ?", (lesson_id, version)
            ).fetchone()
            links = {(item, "evidence") for item in evidence} | {(item, "counterexample") for item in counterexamples}
            if existing:
                old_links = set(self.connection.execute(
                    "SELECT digest_id, kind FROM lesson_evidence WHERE lesson_id = ? AND version = ?", (lesson_id, version)
                ).fetchall())
                if existing != (summary, encoded, status) or old_links != links:
                    raise ValueError("lesson version already has different content")
            else:
                self.connection.execute("INSERT INTO lessons VALUES (?, ?, ?, ?, ?, ?)",
                                        (lesson_id, version, summary, encoded, status, _now()))
                self.connection.executemany("INSERT INTO lesson_evidence VALUES (?, ?, ?, ?)",
                                            [(lesson_id, version, item, kind) for item, kind in links])
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise

    def get_digest(self, digest_id):
        row = self.connection.execute(
            "SELECT d.trial_id, d.artifact_id, d.summary, d.created_at, a.kind, a.path, a.sha256 "
            "FROM digests d JOIN artifacts a ON a.artifact_id = d.artifact_id "
            "WHERE d.digest_id = ? AND a.visibility = 'research'", (digest_id,)
        ).fetchone()
        if row is None:
            raise ValueError("unknown research digest")
        return dict(zip(("trial_id", "artifact_id", "summary", "created_at", "artifact_kind", "artifact_path", "artifact_sha256"), row))

    def search_lessons(self, conditions, keyword=""):
        if not isinstance(conditions, dict) or not isinstance(keyword, str):
            raise ValueError("invalid search")
        rows = self.connection.execute(
            "SELECT lesson_id, version, summary, applicability, status FROM lessons l "
            "WHERE version = (SELECT MAX(version) FROM lessons WHERE lesson_id = l.lesson_id) "
            "AND status IN ('tentative', 'replicated') ORDER BY lesson_id"
        )
        results = []
        for lesson_id, version, summary, encoded, status in rows:
            applicability = json.loads(encoded)
            if keyword.casefold() not in summary.casefold():
                continue
            if not all(conditions.get(key) == value for key, value in applicability.items()):
                continue
            links = self.connection.execute(
                "SELECT digest_id, kind FROM lesson_evidence WHERE lesson_id = ? AND version = ? ORDER BY kind, digest_id",
                (lesson_id, version),
            ).fetchall()
            results.append({"lesson_id": lesson_id, "version": version, "summary": summary,
                            "applicability": applicability, "status": status,
                            "evidence": [item for item, kind in links if kind == "evidence"],
                            "counterexamples": [item for item, kind in links if kind == "counterexample"]})
        return results
