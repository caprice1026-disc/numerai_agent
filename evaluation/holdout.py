"""凍結候補とHoldout照会の予約を管理する。"""

from datetime import date
import hashlib
import json
import uuid

from registry.store import _identifier, _json, _now


COMPONENTS = {"model", "preprocessing", "features", "inference_code", "dependencies", "neutralization", "ensemble"}


def _hash(value):
    return isinstance(value, str) and len(value) == 64 and all(character in "0123456789abcdef" for character in value)


def freeze_candidate(components):
    if not isinstance(components, dict) or set(components) != COMPONENTS or not all(_hash(value) for value in components.values()):
        raise ValueError("candidate must contain all required component SHA-256 hashes")
    return hashlib.sha256(_json(components).encode("utf-8")).hexdigest()


def _date(value):
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value:
            raise ValueError
        return parsed
    except (TypeError, ValueError) as exc:
        raise ValueError("dates must use YYYY-MM-DD") from exc


class HoldoutLedger:
    def __init__(self, registry):
        self.connection = registry.connection
        self.connection.executescript("""
            CREATE TABLE IF NOT EXISTS holdout_candidates (
                candidate_id TEXT PRIMARY KEY, components TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS holdout_cohorts (
                cohort_id TEXT PRIMARY KEY, definition TEXT NOT NULL,
                label_start TEXT NOT NULL, label_end TEXT NOT NULL, max_queries INTEGER NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS holdout_queries (
                query_id TEXT PRIMARY KEY, cohort_id TEXT NOT NULL REFERENCES holdout_cohorts(cohort_id),
                candidate_id TEXT NOT NULL REFERENCES holdout_candidates(candidate_id),
                state TEXT NOT NULL, decision TEXT, receipt_sha256 TEXT, created_at TEXT NOT NULL, completed_at TEXT,
                UNIQUE(cohort_id, candidate_id)
            );
            CREATE TABLE IF NOT EXISTS holdout_jobs (
                query_id TEXT PRIMARY KEY REFERENCES holdout_queries(query_id),
                job_id TEXT UNIQUE NOT NULL, created_at TEXT NOT NULL
            );
        """)

    def register_candidate(self, components):
        candidate_id = freeze_candidate(components)
        encoded = _json(components)
        self.connection.execute("INSERT OR IGNORE INTO holdout_candidates VALUES (?, ?, ?)", (candidate_id, encoded, _now()))
        row = self.connection.execute("SELECT components FROM holdout_candidates WHERE candidate_id = ?", (candidate_id,)).fetchone()
        if row is None or row[0] != encoded:
            raise ValueError("candidate hash collision")
        return candidate_id

    def register_cohort(self, cohort_id, definition):
        _identifier(cohort_id, "cohort_id")
        fields = {"start", "end", "label_start", "label_end", "target", "dataset_sha256", "coverage_sha256",
                  "policy_sha256", "exposure_history_sha256", "max_queries"}
        if not isinstance(definition, dict) or set(definition) != fields:
            raise ValueError("cohort definition has missing or unexpected fields")
        start, end, label_start, label_end = [_date(definition[name]) for name in ("start", "end", "label_start", "label_end")]
        if start > end or label_start > label_end:
            raise ValueError("invalid cohort interval")
        if not isinstance(definition["target"], str) or not definition["target"].startswith("target_"):
            raise ValueError("target must be explicit")
        if not all(_hash(definition[name]) for name in ("dataset_sha256", "coverage_sha256", "policy_sha256", "exposure_history_sha256")):
            raise ValueError("cohort references must be SHA-256 hashes")
        limit = definition["max_queries"]
        if type(limit) is not int or limit < 0:
            raise ValueError("max_queries must be a non-negative integer")
        encoded = _json(definition)
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            existing = self.connection.execute("SELECT definition FROM holdout_cohorts WHERE cohort_id = ?", (cohort_id,)).fetchone()
            if existing:
                if existing[0] != encoded:
                    raise ValueError("cohort ID already has different content")
            else:
                for old_json, old_label_start, old_label_end in self.connection.execute(
                    "SELECT definition, label_start, label_end FROM holdout_cohorts"
                ):
                    old = json.loads(old_json)
                    label_overlap = old_label_start <= label_end.isoformat() and old_label_end >= label_start.isoformat()
                    date_overlap = old["start"] <= end.isoformat() and old["end"] >= start.isoformat()
                    if label_overlap or date_overlap:
                        raise ValueError("cohort date or label interval overlaps an existing cohort")
                self.connection.execute("INSERT INTO holdout_cohorts VALUES (?, ?, ?, ?, ?, ?)",
                                        (cohort_id, encoded, label_start.isoformat(), label_end.isoformat(), limit, _now()))
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise

    def reserve(self, cohort_id, candidate_id):
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            existing = self.connection.execute("SELECT query_id FROM holdout_queries WHERE cohort_id = ? AND candidate_id = ?",
                                               (cohort_id, candidate_id)).fetchone()
            if existing:
                query_id = existing[0]
            else:
                cohort = self.connection.execute("SELECT max_queries FROM holdout_cohorts WHERE cohort_id = ?", (cohort_id,)).fetchone()
                candidate = self.connection.execute("SELECT 1 FROM holdout_candidates WHERE candidate_id = ?", (candidate_id,)).fetchone()
                if cohort is None or candidate is None:
                    raise ValueError("unknown cohort or candidate")
                count = self.connection.execute("SELECT COUNT(*) FROM holdout_queries WHERE cohort_id = ?", (cohort_id,)).fetchone()[0]
                if count >= cohort[0]:
                    raise ValueError("holdout query limit exceeded")
                query_id = uuid.uuid4().hex
                self.connection.execute("INSERT INTO holdout_queries VALUES (?, ?, ?, 'reserved', NULL, NULL, ?, NULL)",
                                        (query_id, cohort_id, candidate_id, _now()))
            self.connection.execute("COMMIT")
            return query_id
        except Exception:
            self.connection.execute("ROLLBACK")
            raise

    def claim(self, query_id, job_id):
        _identifier(job_id, "job_id")
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            row = self.connection.execute("SELECT state FROM holdout_queries WHERE query_id = ?", (query_id,)).fetchone()
            existing = self.connection.execute("SELECT job_id FROM holdout_jobs WHERE query_id = ?", (query_id,)).fetchone()
            if row is None:
                raise ValueError("unknown query")
            if existing:
                if existing[0] != job_id:
                    raise ValueError("query already has a different job")
                claimed = False
            elif row[0] == "reserved":
                self.connection.execute("INSERT INTO holdout_jobs VALUES (?, ?, ?)", (query_id, job_id, _now()))
                self.connection.execute("UPDATE holdout_queries SET state = 'running' WHERE query_id = ?", (query_id,))
                claimed = True
            else:
                raise ValueError("query is not available to claim")
            self.connection.execute("COMMIT")
            return claimed
        except Exception:
            self.connection.execute("ROLLBACK")
            raise

    def finish(self, query_id, decision, receipt_sha256):
        if decision not in ("pass", "fail", "invalid") or not _hash(receipt_sha256):
            raise ValueError("invalid decision or receipt")
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            row = self.connection.execute("SELECT state, decision, receipt_sha256 FROM holdout_queries WHERE query_id = ?", (query_id,)).fetchone()
            if row is None:
                raise ValueError("unknown query")
            if row == ("completed", decision, receipt_sha256):
                pass
            elif row == ("running", None, None):
                self.connection.execute("UPDATE holdout_queries SET state = 'completed', decision = ?, receipt_sha256 = ?, completed_at = ? WHERE query_id = ?",
                                        (decision, receipt_sha256, _now(), query_id))
            else:
                raise ValueError("query already completed with different result")
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise

    def get_query(self, query_id):
        row = self.connection.execute("SELECT cohort_id, candidate_id, state, decision, receipt_sha256 FROM holdout_queries WHERE query_id = ?", (query_id,)).fetchone()
        if row is None:
            raise ValueError("unknown query")
        return dict(zip(("cohort_id", "candidate_id", "state", "decision", "receipt_sha256"), row))
