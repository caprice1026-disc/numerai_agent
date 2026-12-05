"""凍結候補とHoldout照会の予約を管理する。"""

from datetime import date
import hashlib
import json
import math
import sqlite3
import uuid

from registry.store import _identifier, _json, _now


COMPONENTS = {"model", "preprocessing", "features", "inference_code", "dependencies", "neutralization", "ensemble"}


def _hash(value):
    return isinstance(value, str) and len(value) == 64 and all(character in "0123456789abcdef" for character in value)


def freeze_candidate(components):
    if not isinstance(components, dict) or set(components) != COMPONENTS or not all(_hash(value) for value in components.values()):
        raise ValueError("candidate must contain all required component SHA-256 hashes")
    return hashlib.sha256(_json(components).encode("utf-8")).hexdigest()


def policy_hash(policy):
    required = {"min_dates", "min_mean_difference", "min_yearly_difference", "scorer_version", "numerai_tools_version"}
    if not isinstance(policy, dict) or set(policy) != required:
        raise ValueError("invalid promotion policy fields")
    if type(policy["min_dates"]) is not int or policy["min_dates"] <= 0:
        raise ValueError("min_dates must be positive")
    for name in ("min_mean_difference", "min_yearly_difference"):
        value = policy[name]
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError(f"{name} must be finite")
    _identifier(policy["scorer_version"], "scorer_version")
    _identifier(policy["numerai_tools_version"], "numerai_tools_version")
    return hashlib.sha256(_json(policy).encode("utf-8")).hexdigest()


def evaluate_gate(cohort, candidate_id, policy, review, metrics):
    """固定policy、独立review、同一coverageの正式metricsを機械判定する。"""
    if not isinstance(cohort, dict) or policy_hash(policy) != cohort.get("policy_sha256"):
        raise ValueError("promotion policy does not match the frozen cohort")
    if not _hash(candidate_id) or not isinstance(review, dict) or review.get("candidate_id") != candidate_id:
        raise ValueError("review does not match the frozen candidate")
    if type(review.get("approved")) is not bool or not _hash(review.get("receipt_sha256")):
        raise ValueError("independent review receipt is incomplete")
    if (not isinstance(metrics, dict) or metrics.get("key_sha256") != cohort.get("coverage_sha256")
            or metrics.get("spec_version") != policy["scorer_version"]
            or metrics.get("numerai_tools_version") != policy["numerai_tools_version"]):
        raise ValueError("metric coverage or scorer version does not match")
    daily = metrics.get("daily")
    if not isinstance(daily, list) or not daily:
        raise ValueError("daily metrics are missing")
    seen = set()
    by_year = {}
    differences = []
    for entry in daily:
        if not isinstance(entry, dict):
            raise ValueError("invalid daily metric")
        day = _date(entry.get("date"))
        if day in seen or not _date(cohort["start"]) <= day <= _date(cohort["end"]):
            raise ValueError("daily metric date is duplicated or outside the cohort")
        seen.add(day)
        values = [entry.get(name) for name in ("candidate", "baseline", "difference")]
        if any(type(value) not in (int, float) or not math.isfinite(value) for value in values):
            raise ValueError("daily metric is non-finite")
        if not math.isclose(values[0] - values[1], values[2], rel_tol=1e-12, abs_tol=1e-12):
            raise ValueError("daily difference is inconsistent")
        if type(entry.get("count")) is not int or entry["count"] < 2:
            raise ValueError("daily coverage is invalid")
        differences.append(values[2])
        by_year.setdefault(str(day.year), []).append(values[2])
    mean_difference = sum(differences) / len(differences)
    if (type(metrics.get("mean_difference")) not in (int, float)
            or not math.isclose(metrics["mean_difference"], mean_difference, rel_tol=1e-12, abs_tol=1e-12)):
        raise ValueError("aggregate difference is inconsistent")
    yearly = metrics.get("yearly_mean_difference")
    if not isinstance(yearly, dict) or set(yearly) != set(by_year):
        raise ValueError("yearly metrics are incomplete")
    for year, values in by_year.items():
        value = yearly[year]
        if type(value) not in (int, float) or not math.isfinite(value) or not math.isclose(value, sum(values) / len(values), rel_tol=1e-12, abs_tol=1e-12):
            raise ValueError("yearly metric is inconsistent")
    reasons = []
    if not review["approved"]:
        reasons.append("review")
    if len(daily) < policy["min_dates"]:
        reasons.append("date_count")
    if mean_difference < policy["min_mean_difference"]:
        reasons.append("mean_difference")
    if any(value < policy["min_yearly_difference"] for value in yearly.values()):
        reasons.append("yearly_difference")
    return {"decision": "fail" if reasons else "pass", "reasons": reasons}


def _date(value):
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value:
            raise ValueError
        return parsed
    except (TypeError, ValueError) as exc:
        raise ValueError("dates must use YYYY-MM-DD") from exc


def _overlaps(first, second):
    date_overlap = first["start"] <= second["end"] and second["start"] <= first["end"]
    label_overlap = first["label_start"] <= second["label_end"] and second["label_start"] <= first["label_end"]
    return date_overlap or label_overlap


def _cohort_label_bounds(definition):
    start, end, label_start, label_end = [_date(definition[name]) for name in ("start", "end", "label_start", "label_end")]
    if start > end or label_start > label_end or start > label_start or end > label_end:
        raise ValueError("invalid cohort interval: label bounds must follow the corresponding data bounds")
    return label_start, label_end


def _validate_exposure(definition):
    fields = {"start", "end", "label_start", "label_end", "target", "source", "evidence_sha256"}
    if not isinstance(definition, dict) or set(definition) != fields:
        raise ValueError("exposure definition has missing or unexpected fields")
    start, end, label_start, label_end = [_date(definition[name]) for name in ("start", "end", "label_start", "label_end")]
    if start > end or label_start > label_end:
        raise ValueError("invalid exposure interval")
    _identifier(definition["target"], "target")
    _identifier(definition["source"], "source")
    if not _hash(definition["evidence_sha256"]):
        raise ValueError("exposure evidence must be a SHA-256 hash")


def _read_exposures(connection):
    result = {}
    for exposure_id, encoded in connection.execute("SELECT exposure_id, definition FROM holdout_exposures"):
        _identifier(exposure_id, "exposure_id")
        definition = json.loads(encoded)
        _validate_exposure(definition)
        result[exposure_id] = definition
    return result


def _encode_history(exposures):
    return _json([{"exposure_id": key, "definition": exposures[key]} for key in sorted(exposures)])


def exposure_history_verified(connection, cohort_id, definition):
    """登録時に固定した履歴と、その後に記録された露出を照合する。"""
    try:
        _cohort_label_bounds(definition)
        row = connection.execute(
            "SELECT h.history_sha256, s.snapshot FROM holdout_cohort_histories h "
            "LEFT JOIN holdout_history_snapshots s ON s.sha256 = h.history_sha256 WHERE h.cohort_id = ?",
            (cohort_id,),
        ).fetchone()
        if row is None:
            legacy = connection.execute(
                "SELECT a.history_sha256, s.snapshot, a.audit_sha256 FROM holdout_history_attestations a "
                "LEFT JOIN holdout_history_snapshots s ON s.sha256 = a.history_sha256 WHERE a.cohort_id = ?",
                (cohort_id,),
            ).fetchone()
            if legacy is None or not _hash(legacy[2]):
                return False
            row = legacy[:2]
        elif row[0] != definition["exposure_history_sha256"]:
            return False
        digest, snapshot = row
        if not _hash(digest) or not isinstance(snapshot, str) or hashlib.sha256(snapshot.encode("utf-8")).hexdigest() != digest:
            return False
        current = _read_exposures(connection)
        frozen = {entry["exposure_id"]: current[entry["exposure_id"]] for entry in json.loads(snapshot)}
        return snapshot == _encode_history(frozen) and not any(_overlaps(definition, item) for item in current.values())
    except (KeyError, TypeError, ValueError, sqlite3.OperationalError):
        return False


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
            CREATE TABLE IF NOT EXISTS holdout_exposures (
                exposure_id TEXT PRIMARY KEY, definition TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS holdout_history_snapshots (
                sha256 TEXT PRIMARY KEY, snapshot TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS holdout_invalidated (
                cohort_id TEXT PRIMARY KEY REFERENCES holdout_cohorts(cohort_id),
                exposure_id TEXT NOT NULL REFERENCES holdout_exposures(exposure_id), created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS holdout_history_attestations (
                cohort_id TEXT PRIMARY KEY REFERENCES holdout_cohorts(cohort_id),
                history_sha256 TEXT NOT NULL REFERENCES holdout_history_snapshots(sha256),
                audit_sha256 TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS holdout_cohort_histories (
                cohort_id TEXT PRIMARY KEY REFERENCES holdout_cohorts(cohort_id),
                history_sha256 TEXT NOT NULL REFERENCES holdout_history_snapshots(sha256)
            );
            CREATE TABLE IF NOT EXISTS holdout_receipts (
                query_id TEXT PRIMARY KEY REFERENCES holdout_queries(query_id),
                receipt_json TEXT NOT NULL, sha256 TEXT NOT NULL
            );
        """)

    def exposure_history_hash(self):
        history = _encode_history(_read_exposures(self.connection))
        return hashlib.sha256(history.encode("utf-8")).hexdigest()

    def _history_verified(self, cohort_id, definition):
        return exposure_history_verified(self.connection, cohort_id, definition)

    def _store_history(self, digest, history):
        self.connection.execute("INSERT OR IGNORE INTO holdout_history_snapshots VALUES (?, ?, ?)",
                                (digest, history, _now()))
        if self.connection.execute("SELECT snapshot FROM holdout_history_snapshots WHERE sha256 = ?", (digest,)).fetchone() != (history,):
            raise ValueError("stored exposure history snapshot differs")

    def attest_legacy_cohort(self, cohort_id, audit_sha256):
        """旧cohortの履歴を別途監査した証拠に基づき、現在の台帳snapshotと紐付ける。"""
        if not _hash(audit_sha256):
            raise ValueError("audit must be a SHA-256 hash")
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            row = self.connection.execute("SELECT definition FROM holdout_cohorts WHERE cohort_id = ?", (cohort_id,)).fetchone()
            if row is None:
                raise ValueError("unknown cohort")
            if self.connection.execute("SELECT 1 FROM holdout_cohort_histories WHERE cohort_id = ?", (cohort_id,)).fetchone():
                raise ValueError("legacy audit requires a cohort without a registered history")
            if self.connection.execute("SELECT 1 FROM holdout_invalidated WHERE cohort_id = ?", (cohort_id,)).fetchone():
                raise ValueError("cohort is invalidated by known exposure")
            definition = json.loads(row[0])
            existing = self.connection.execute("SELECT audit_sha256 FROM holdout_history_attestations WHERE cohort_id = ?", (cohort_id,)).fetchone()
            if existing:
                if existing[0] != audit_sha256:
                    raise ValueError("cohort already has a different audit")
            else:
                exposures = _read_exposures(self.connection)
                if any(_overlaps(definition, item) for item in exposures.values()):
                    raise ValueError("cohort overlaps a known exposure")
                history = _encode_history(exposures)
                digest = hashlib.sha256(history.encode("utf-8")).hexdigest()
                self._store_history(digest, history)
                self.connection.execute("INSERT INTO holdout_history_attestations VALUES (?, ?, ?, ?)", (cohort_id, digest, audit_sha256, _now()))
            if not self._history_verified(cohort_id, definition):
                raise ValueError("cohort exposure history is unverified")
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise

    def record_exposure(self, exposure_id, definition):
        _identifier(exposure_id, "exposure_id")
        _validate_exposure(definition)
        encoded = _json(definition)
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            existing = self.connection.execute("SELECT definition FROM holdout_exposures WHERE exposure_id = ?", (exposure_id,)).fetchone()
            if existing:
                if existing[0] != encoded:
                    raise ValueError("exposure ID already has different content")
            else:
                now = _now()
                self.connection.execute("INSERT INTO holdout_exposures VALUES (?, ?, ?)", (exposure_id, encoded, now))
                for cohort_id, cohort_json in self.connection.execute("SELECT cohort_id, definition FROM holdout_cohorts").fetchall():
                    if _overlaps(json.loads(cohort_json), definition):
                        self.connection.execute("INSERT OR IGNORE INTO holdout_invalidated VALUES (?, ?, ?)",
                                                (cohort_id, exposure_id, now))
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise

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
        label_start, label_end = _cohort_label_bounds(definition)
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
                if not self._history_verified(cohort_id, definition):
                    raise ValueError("existing cohort exposure history is unverified")
            else:
                exposures = _read_exposures(self.connection)
                history = _encode_history(exposures)
                history_hash = hashlib.sha256(history.encode("utf-8")).hexdigest()
                if history_hash != definition["exposure_history_sha256"]:
                    raise ValueError("exposure history snapshot does not match")
                for exposure in exposures.values():
                    if _overlaps(exposure, definition):
                        raise ValueError("cohort overlaps a known exposure")
                for (old_json,) in self.connection.execute("SELECT definition FROM holdout_cohorts"):
                    if _overlaps(json.loads(old_json), definition):
                        raise ValueError("cohort date or label interval overlaps an existing cohort")
                self._store_history(history_hash, history)
                self.connection.execute("INSERT INTO holdout_cohorts VALUES (?, ?, ?, ?, ?, ?)",
                                        (cohort_id, encoded, label_start.isoformat(), label_end.isoformat(), limit, _now()))
                self.connection.execute("INSERT INTO holdout_cohort_histories VALUES (?, ?)", (cohort_id, history_hash))
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise

    def reserve(self, cohort_id, candidate_id):
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            cohort_row = self.connection.execute(
                "SELECT c.max_queries, c.definition, i.exposure_id FROM holdout_cohorts c "
                "LEFT JOIN holdout_invalidated i ON i.cohort_id = c.cohort_id WHERE c.cohort_id = ?", (cohort_id,)
            ).fetchone()
            if cohort_row is None:
                raise ValueError("unknown cohort")
            if cohort_row[2] is not None:
                raise ValueError("cohort is invalidated by known exposure")
            if not self._history_verified(cohort_id, json.loads(cohort_row[1])):
                raise ValueError("cohort exposure history is unverified")
            existing = self.connection.execute("SELECT query_id FROM holdout_queries WHERE cohort_id = ? AND candidate_id = ?",
                                               (cohort_id, candidate_id)).fetchone()
            if existing:
                query_id = existing[0]
            else:
                candidate = self.connection.execute("SELECT 1 FROM holdout_candidates WHERE candidate_id = ?", (candidate_id,)).fetchone()
                if candidate is None:
                    raise ValueError("unknown cohort or candidate")
                count = self.connection.execute("SELECT COUNT(*) FROM holdout_queries WHERE cohort_id = ?", (cohort_id,)).fetchone()[0]
                if count >= cohort_row[0]:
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
            row = self.connection.execute(
                "SELECT q.state, i.exposure_id, c.definition FROM holdout_queries q "
                "JOIN holdout_cohorts c ON c.cohort_id = q.cohort_id "
                "LEFT JOIN holdout_invalidated i ON i.cohort_id = c.cohort_id WHERE q.query_id = ?", (query_id,)
            ).fetchone()
            existing = self.connection.execute("SELECT job_id FROM holdout_jobs WHERE query_id = ?", (query_id,)).fetchone()
            if row is None:
                raise ValueError("unknown query")
            if row[1] is not None:
                raise ValueError("cohort is invalidated by known exposure")
            cohort_id = self.connection.execute("SELECT cohort_id FROM holdout_queries WHERE query_id = ?", (query_id,)).fetchone()[0]
            if not self._history_verified(cohort_id, json.loads(row[2])):
                raise ValueError("cohort exposure history is unverified")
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

    def finish(self, query_id, policy, review, metrics):
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            row = self.connection.execute(
                "SELECT q.state, q.decision, q.receipt_sha256, q.candidate_id, c.definition, i.exposure_id "
                "FROM holdout_queries q JOIN holdout_cohorts c ON c.cohort_id = q.cohort_id "
                "LEFT JOIN holdout_invalidated i ON i.cohort_id = c.cohort_id WHERE q.query_id = ?", (query_id,)
            ).fetchone()
            if row is None:
                raise ValueError("unknown query")
            if row[5] is not None:
                raise ValueError("cohort is invalidated by known exposure")
            cohort_id = self.connection.execute("SELECT cohort_id FROM holdout_queries WHERE query_id = ?", (query_id,)).fetchone()[0]
            if not self._history_verified(cohort_id, json.loads(row[4])):
                raise ValueError("cohort exposure history is unverified")
            decision = evaluate_gate(json.loads(row[4]), row[3], policy, review, metrics)["decision"]
            receipt = {"query_id": query_id, "candidate_id": row[3], "cohort": json.loads(row[4]),
                       "policy": policy, "review": review, "metrics": metrics, "decision": decision}
            receipt_json = _json(receipt)
            receipt_sha256 = hashlib.sha256(receipt_json.encode("utf-8")).hexdigest()
            if row[:3] == ("completed", decision, receipt_sha256):
                pass
            elif row[:3] == ("running", None, None):
                self.connection.execute("UPDATE holdout_queries SET state = 'completed', decision = ?, receipt_sha256 = ?, completed_at = ? WHERE query_id = ?",
                                        (decision, receipt_sha256, _now(), query_id))
            else:
                raise ValueError("query already completed with different result")
            existing_receipt = self.connection.execute("SELECT receipt_json, sha256 FROM holdout_receipts WHERE query_id = ?", (query_id,)).fetchone()
            if existing_receipt and existing_receipt != (receipt_json, receipt_sha256):
                raise ValueError("stored receipt differs from the decision")
            if not existing_receipt:
                self.connection.execute("INSERT INTO holdout_receipts VALUES (?, ?, ?)", (query_id, receipt_json, receipt_sha256))
            self.connection.execute("COMMIT")
            return decision
        except Exception:
            self.connection.execute("ROLLBACK")
            raise

    def get_query(self, query_id):
        row = self.connection.execute(
            "SELECT q.cohort_id, q.candidate_id, q.state, q.decision, q.receipt_sha256, i.exposure_id "
            "FROM holdout_queries q LEFT JOIN holdout_invalidated i ON i.cohort_id = q.cohort_id WHERE q.query_id = ?", (query_id,)
        ).fetchone()
        if row is None:
            raise ValueError("unknown query")
        return dict(zip(("cohort_id", "candidate_id", "state", "decision", "receipt_sha256", "invalidating_exposure_id"), row))

    def get_protected_receipt(self, query_id):
        row = self.connection.execute("SELECT receipt_json, sha256 FROM holdout_receipts WHERE query_id = ?", (query_id,)).fetchone()
        if row is None:
            raise ValueError("unknown protected receipt")
        if hashlib.sha256(row[0].encode("utf-8")).hexdigest() != row[1]:
            raise ValueError("protected receipt hash mismatch")
        return json.loads(row[0])
