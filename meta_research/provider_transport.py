"""計数・生成の HTTP 試行と観測できた応答識別子を保存する。"""

from contextlib import closing, contextmanager
import json
from pathlib import Path
import re
import sqlite3

from registry.store import _identifier, _now


class TransportRefused(ValueError):
    """手順の HTTP 試行枠を使い切った。"""


def valid_provider_request_id(value):
    return isinstance(value, str) and 1 <= len(value) <= 512 and all("!" <= character <= "~" for character in value)


def _sha256(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _validate_operation(slot_id, operation):
    _identifier(slot_id, "slot_id")
    if operation not in ("count", "generate"):
        raise ValueError("invalid provider HTTP operation")


class ProviderHttpLedger:
    def __init__(self, path, study_arm, request_budget):
        self.study_arm = _identifier(study_arm, "study_arm")
        if type(request_budget) is not int or request_budget <= 0:
            raise ValueError("provider HTTP request budget must be a positive integer")
        self.request_budget = request_budget
        self._database = Path(path).resolve(strict=True).as_uri() + "?mode=rw"
        with self._write() as connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS provider_http_requests (
                    slot_id TEXT NOT NULL REFERENCES attempts(attempt_id),
                    operation TEXT NOT NULL CHECK (operation IN ('count', 'generate')),
                    client_request_id TEXT NOT NULL UNIQUE,
                    request_sha256 TEXT NOT NULL,
                    input_sha256 TEXT NOT NULL,
                    state TEXT NOT NULL CHECK (state IN ('dispatching', 'received', 'rejected', 'unknown')),
                    http_status INTEGER,
                    provider_request_id TEXT,
                    response_sha256 TEXT,
                    created_at TEXT NOT NULL,
                    ended_at TEXT,
                    PRIMARY KEY (slot_id, operation)
                )
            """)

    @contextmanager
    def _write(self):
        with closing(sqlite3.connect(self._database, uri=True, isolation_level=None, timeout=30)) as connection:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("BEGIN IMMEDIATE")
            try:
                yield connection
                connection.execute("COMMIT")
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise

    def start(self, slot_id, operation, request_sha256, input_sha256):
        """送信前の試行枠を確定し、固定のクライアント要求 ID を返す。"""
        _validate_operation(slot_id, operation)
        if not _sha256(request_sha256) or not _sha256(input_sha256):
            raise ValueError("provider HTTP input and request require SHA-256 digests")
        if operation == "count" and request_sha256 != input_sha256:
            raise ValueError("provider count request must match its input digest")
        client_request_id = "count-" + slot_id if operation == "count" else slot_id
        attempt_status = "reserved" if operation == "count" else "running"
        with self._write() as connection:
            registered = connection.execute("SELECT limits_json FROM budget_limits WHERE campaign_id=?", (self.study_arm,)).fetchone()
            limits = json.loads(registered[0]) if registered is not None else {}
            requests = limits.get("requests") if isinstance(limits, dict) else None
            if type(requests) is not int or requests != self.request_budget:
                raise ValueError("provider HTTP request budget differs from the registered limit")
            attempt = connection.execute("SELECT trial_id, stage, status FROM attempts WHERE attempt_id=?", (slot_id,)).fetchone()
            if attempt != (self.study_arm, "provider-request", attempt_status):
                raise ValueError("provider HTTP slot is not in the expected attempt state")
            if connection.execute("SELECT 1 FROM provider_http_requests WHERE client_request_id=?", (client_request_id,)).fetchone():
                raise ValueError("provider HTTP operation already has a dispatch reservation")
            if operation == "generate":
                count = connection.execute(
                    "SELECT state, input_sha256 FROM provider_http_requests WHERE slot_id=? AND operation='count'", (slot_id,)
                ).fetchone()
                if count != ("received", input_sha256):
                    raise ValueError("provider generation requires a received count for the same input")
                reservation = connection.execute(
                    "SELECT 1 FROM budget_reservations WHERE reservation_id=? AND campaign_id=?", (slot_id, self.study_arm)
                ).fetchone()
                if reservation is None:
                    raise ValueError("provider generation requires a committed budget reservation")
            used, = connection.execute(
                "SELECT COUNT(*) FROM provider_http_requests p JOIN attempts a ON a.attempt_id=p.slot_id "
                "WHERE a.trial_id=? AND a.stage='provider-request' AND p.operation=?", (self.study_arm, operation)
            ).fetchone()
            if used >= requests:
                raise TransportRefused("provider HTTP request budget exceeded")
            connection.execute(
                "INSERT INTO provider_http_requests (slot_id, operation, client_request_id, request_sha256, input_sha256, "
                "state, created_at) VALUES (?, ?, ?, ?, ?, 'dispatching', ?)",
                (slot_id, operation, client_request_id, request_sha256, input_sha256, _now()),
            )
        return client_request_id

    def finish(self, slot_id, operation, *, state, http_status, provider_request_id, response_sha256):
        """送信結果を一度だけ確定し、不明な情報は NULL として保存する。"""
        _validate_operation(slot_id, operation)
        if state not in ("received", "rejected", "unknown"):
            raise ValueError("invalid provider HTTP result state")
        if http_status is not None and (type(http_status) is not int or not 100 <= http_status <= 599):
            raise ValueError("invalid provider HTTP response status")
        if provider_request_id is not None and not valid_provider_request_id(provider_request_id):
            raise ValueError("invalid provider request ID")
        if response_sha256 is not None and not _sha256(response_sha256):
            raise ValueError("invalid provider HTTP response digest")
        if state == "received" and (http_status != 200 or provider_request_id is None or response_sha256 is None):
            raise ValueError("received provider HTTP response requires status 200, request ID and digest")
        if http_status is None and (state == "rejected" or provider_request_id is not None or response_sha256 is not None):
            raise ValueError("provider HTTP response metadata requires an observed status")

        result = (state, http_status, provider_request_id, response_sha256)
        with self._write() as connection:
            previous = connection.execute(
                "SELECT p.state, p.http_status, p.provider_request_id, p.response_sha256 FROM provider_http_requests p "
                "JOIN attempts a ON a.attempt_id=p.slot_id WHERE p.slot_id=? AND p.operation=? "
                "AND a.trial_id=? AND a.stage='provider-request'", (slot_id, operation, self.study_arm)
            ).fetchone()
            if previous is None:
                raise ValueError("provider HTTP operation has no dispatch reservation")
            if previous[0] == "dispatching":
                connection.execute(
                    "UPDATE provider_http_requests SET state=?, http_status=?, provider_request_id=?, response_sha256=?, ended_at=? "
                    "WHERE slot_id=? AND operation=?", (*result, _now(), slot_id, operation)
                )
            elif previous != result:
                raise ValueError("provider HTTP result cannot be replaced")
