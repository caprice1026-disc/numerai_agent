"""提出要求とremote照合の状態を重複なく保存する。"""

import json
import hashlib

from evaluation.holdout import _hash, evaluate_gate
from registry.store import _identifier, _json, _now


class DeploymentLedger:
    def __init__(self, registry):
        self.connection = registry.connection
        self.connection.executescript("""
            CREATE TABLE IF NOT EXISTS deployment_requests (
                request_id TEXT PRIMARY KEY, model_id TEXT NOT NULL, round_number INTEGER NOT NULL,
                candidate_id TEXT NOT NULL, holdout_query_id TEXT NOT NULL,
                package_sha256 TEXT NOT NULL, spec TEXT NOT NULL, state TEXT NOT NULL,
                remote_id TEXT UNIQUE, created_at TEXT NOT NULL
            );
            CREATE UNIQUE INDEX IF NOT EXISTS one_active_deployment
                ON deployment_requests(model_id, round_number)
                WHERE state IN ('prepared', 'sending', 'unknown', 'tracking');
            CREATE TABLE IF NOT EXISTS deployment_observations (
                observation_id TEXT PRIMARY KEY, request_id TEXT NOT NULL REFERENCES deployment_requests(request_id),
                observation TEXT NOT NULL, created_at TEXT NOT NULL
            );
        """)

    def _check_holdout(self, candidate_id, query_id):
        row = self.connection.execute(
            "SELECT q.candidate_id, q.state, q.decision, c.definition, i.exposure_id, q.cohort_id, q.receipt_sha256 "
            "FROM holdout_queries q JOIN holdout_cohorts c ON c.cohort_id = q.cohort_id "
            "LEFT JOIN holdout_invalidated i ON i.cohort_id = c.cohort_id WHERE q.query_id = ?", (query_id,)
        ).fetchone()
        if row is None or row[:3] != (candidate_id, "completed", "pass") or row[4] is not None:
            raise ValueError("candidate has no matching passed holdout")
        receipt = self.connection.execute("SELECT receipt_json, sha256 FROM holdout_receipts WHERE query_id = ?", (query_id,)).fetchone()
        if (receipt is None or receipt[1] != row[6]
                or hashlib.sha256(receipt[0].encode("utf-8")).hexdigest() != receipt[1]):
            raise ValueError("holdout receipt is missing or inconsistent")
        try:
            proof = json.loads(receipt[0])
            cohort = json.loads(row[3])
            if (set(proof) != {"query_id", "candidate_id", "cohort", "policy", "review", "metrics", "decision"}
                    or proof["query_id"] != query_id or proof["candidate_id"] != candidate_id
                    or proof["cohort"] != cohort or proof["decision"] != "pass"
                    or evaluate_gate(cohort, candidate_id, proof["policy"], proof["review"], proof["metrics"])["decision"] != "pass"):
                raise ValueError("inconsistent receipt content")
        except (ValueError, TypeError, KeyError) as exc:
            raise ValueError("holdout receipt is missing or inconsistent") from exc
        history_hash = json.loads(row[3])["exposure_history_sha256"]
        snapshot = self.connection.execute("SELECT 1 FROM holdout_cohort_histories WHERE cohort_id = ? AND history_sha256 = ?", (row[5], history_hash)).fetchone()
        attestation = self.connection.execute("SELECT 1 FROM holdout_history_attestations WHERE cohort_id = ?", (row[5],)).fetchone()
        if snapshot is None and attestation is None:
            raise ValueError("holdout exposure history is unverified")

    def _check_package(self, candidate_id, package_sha256):
        raise ValueError("package provenance is unverified; use VerifiedDeploymentLedger")

    def prepare(self, request_id, model_id, round_number, candidate_id, holdout_query_id, package_sha256, spec):
        for value, name in ((request_id, "request_id"), (model_id, "model_id"), (holdout_query_id, "holdout_query_id")):
            _identifier(value, name)
        if type(round_number) is not int or round_number <= 0 or not _hash(candidate_id) or not _hash(package_sha256):
            raise ValueError("invalid round or artifact hash")
        if not isinstance(spec, dict) or not spec:
            raise ValueError("deployment spec must be a non-empty object")
        encoded = _json(spec)
        content = (model_id, round_number, candidate_id, holdout_query_id, package_sha256, encoded)
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            self._check_holdout(candidate_id, holdout_query_id)
            self._check_package(candidate_id, package_sha256)
            existing = self.connection.execute(
                "SELECT model_id, round_number, candidate_id, holdout_query_id, package_sha256, spec "
                "FROM deployment_requests WHERE request_id = ?", (request_id,)
            ).fetchone()
            if existing:
                if existing != content:
                    raise ValueError("request ID already has different content")
            else:
                self.connection.execute("INSERT INTO deployment_requests VALUES (?, ?, ?, ?, ?, ?, ?, 'prepared', NULL, ?)",
                                        (request_id, *content, _now()))
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise

    def claim_send(self, request_id):
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            row = self.connection.execute("SELECT state, candidate_id, holdout_query_id, package_sha256 FROM deployment_requests WHERE request_id = ?", (request_id,)).fetchone()
            if row is None:
                raise ValueError("unknown deployment request")
            self._check_holdout(row[1], row[2])
            self._check_package(row[1], row[3])
            claimed = row[0] == "prepared"
            if claimed:
                self.connection.execute("UPDATE deployment_requests SET state = 'sending' WHERE request_id = ?", (request_id,))
            self.connection.execute("COMMIT")
            return claimed
        except Exception:
            self.connection.execute("ROLLBACK")
            raise

    def mark_unknown(self, request_id):
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            row = self.connection.execute("SELECT state FROM deployment_requests WHERE request_id = ?", (request_id,)).fetchone()
            if row is None or row[0] not in ("sending", "unknown"):
                raise ValueError("request is not awaiting a send result")
            if row[0] == "sending":
                self.connection.execute("UPDATE deployment_requests SET state = 'unknown' WHERE request_id = ?", (request_id,))
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise

    def record_remote_id(self, request_id, remote_id):
        _identifier(remote_id, "remote_id")
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            row = self.connection.execute("SELECT state, remote_id FROM deployment_requests WHERE request_id = ?", (request_id,)).fetchone()
            if row == ("tracking", remote_id):
                pass
            elif row is not None and row[0] in ("sending", "unknown") and row[1] is None:
                self.connection.execute("UPDATE deployment_requests SET state = 'tracking', remote_id = ? WHERE request_id = ?", (remote_id, request_id))
            else:
                raise ValueError("request cannot accept this remote ID")
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise

    def record_observation(self, request_id, observation_id, observation):
        self._record_observation(request_id, observation_id, observation, check_remote=False)

    def record_remote_observation(self, request_id, observation_id, observation):
        """要求の現在の識別情報に一致する remote 観測を保存する。"""
        self._record_observation(request_id, observation_id, observation, check_remote=True)

    def _record_observation(self, request_id, observation_id, observation, *, check_remote):
        _identifier(observation_id, "observation_id")
        if not isinstance(observation, dict) or not observation:
            raise ValueError("observation must be a non-empty object")
        encoded = _json(observation)
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            request = self.connection.execute(
                "SELECT state, model_id, round_number, remote_id, spec FROM deployment_requests WHERE request_id = ?", (request_id,)
            ).fetchone()
            if request is None or request[0] not in ("sending", "unknown", "tracking"):
                raise ValueError("request is not ready for remote observations")
            if check_remote:
                _, model_id, round_number, remote_id, raw_spec = request
                spec = json.loads(raw_spec)
                if not isinstance(spec, dict) or spec.get("remote_kind") not in ("upload", "submission"):
                    raise ValueError("deployment request has no supported remote kind")
                expected = {"version": "deployment-remote-v1", "model_id": model_id, "round_number": round_number,
                            "remote_id": remote_id, "kind": spec["remote_kind"], "expected_tickers": spec.get("expected_tickers")}
                payload = json.loads(encoded)
                for name, value in expected.items():
                    if name not in payload or _json(payload[name]) != _json(value):
                        raise ValueError(f"remote observation {name} differs from the request")
            existing = self.connection.execute(
                "SELECT request_id, observation FROM deployment_observations WHERE observation_id = ?", (observation_id,)
            ).fetchone()
            if existing:
                if existing != (request_id, encoded):
                    raise ValueError("observation ID already has different content")
            else:
                self.connection.execute("INSERT INTO deployment_observations VALUES (?, ?, ?, ?)",
                                        (observation_id, request_id, encoded, _now()))
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise

    def get_request(self, request_id):
        row = self.connection.execute(
            "SELECT model_id, round_number, candidate_id, holdout_query_id, package_sha256, spec, state, remote_id "
            "FROM deployment_requests WHERE request_id = ?", (request_id,)
        ).fetchone()
        if row is None:
            raise ValueError("unknown deployment request")
        return dict(zip(("model_id", "round_number", "candidate_id", "holdout_query_id", "package_sha256", "spec", "state", "remote_id"),
                        (*row[:5], json.loads(row[5]), *row[6:])))

    def observations(self, request_id):
        rows = self.connection.execute(
            "SELECT observation_id, observation, created_at FROM deployment_observations WHERE request_id = ? ORDER BY rowid", (request_id,)
        )
        return [{"observation_id": observation_id, "observation": json.loads(content), "created_at": created_at}
                for observation_id, content, created_at in rows]
