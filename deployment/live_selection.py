"""署名済みの運用判断と保存済みの照合結果をライブ指名へ結び付ける。"""

import hashlib
import json

from evaluation.holdout import _hash
from registry import ssh_signatures
from registry.store import _identifier, _json


ROLE = "live_champion"
NAMESPACE = "numerai-agent-live-selection-v1"
PRINCIPAL = "numerai-live-operator"
_REMOTE_OBSERVATION_VERSION = "deployment-remote-v1"
_SUBMISSION_FIELDS = {"id", "round_number", "round_id", "trigger_id", "selected", "tickers_accepted", "tickers_submitted"}
_UPLOAD_FIELDS = {"id", "model_id", "assigned_model_slots", "validation_status", "diagnostics_status", "trigger_status"}
_TRIGGER_FIELDS = {"id", "round_id", "submission_id", "status"}


def _digest(value):
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def configure_authority(selections, model_id, public_key):
    """モデルに紐付く運用者鍵を固定する。"""
    _identifier(model_id, "model_id")
    ssh_signatures.validate_ed25519_public_key(public_key)
    connection = selections.connection
    connection.execute("BEGIN IMMEDIATE")
    try:
        row = connection.execute("SELECT public_key FROM live_selection_authorities WHERE model_id = ?", (model_id,)).fetchone()
        if row is None:
            connection.execute("INSERT INTO live_selection_authorities VALUES (?, ?)", (model_id, public_key))
        elif row[0] != public_key:
            raise ValueError("live selection authority is already fixed")
        connection.execute("COMMIT")
    except Exception:
        connection.execute("ROLLBACK")
        raise


def _request(connection, model_id, request_id):
    fields = ("model_id", "round_number", "candidate_id", "holdout_query_id", "package_sha256", "spec", "state", "remote_id")
    row = connection.execute(
        "SELECT model_id, round_number, candidate_id, holdout_query_id, package_sha256, spec, state, remote_id "
        "FROM deployment_requests WHERE request_id = ?", (request_id,),
    ).fetchone()
    if row is None or row[0] != model_id or row[6] != "tracking":
        raise ValueError("live selection requires a matching tracking request")
    request = dict(zip(fields, row))
    _identifier(request["remote_id"], "remote_id")
    if (type(request["round_number"]) is not int or request["round_number"] <= 0
            or not _hash(request["candidate_id"]) or not _hash(request["package_sha256"])):
        raise ValueError("live selection request is missing a round, candidate or package")
    spec = json.loads(request["spec"])
    if (not isinstance(spec, dict) or spec.get("remote_kind") not in ("submission", "upload")
            or type(spec.get("expected_tickers")) is not int or spec["expected_tickers"] <= 0):
        raise ValueError("live selection requires a supported remote kind and positive expected ticker count")
    return {**request, "request_id": request_id, "spec": spec}


def _check_observation(observation, request):
    spec = request["spec"]
    expected = {"version": _REMOTE_OBSERVATION_VERSION, "model_id": request["model_id"],
                "round_number": request["round_number"], "remote_id": request["remote_id"],
                "kind": spec["remote_kind"], "expected_tickers": spec["expected_tickers"],
                "status": "selected_with_matching_counts"}
    if (not isinstance(observation, dict) or set(observation) != set(expected) | {"upload", "trigger", "submission"}
            or _json({field: observation[field] for field in expected}) != _json(expected)):
        raise ValueError("live selection requires a matching selected reconciliation observation")
    submission = observation["submission"]
    count = expected["expected_tickers"]
    if (not isinstance(submission, dict) or set(submission) != _SUBMISSION_FIELDS or submission["selected"] is not True
            or _json(submission["round_number"]) != _json(expected["round_number"])
            or _json([submission["tickers_accepted"], submission["tickers_submitted"]]) != _json([count, count])):
        raise ValueError("live selection requires a selected submission with matching round and ticker counts")
    _identifier(submission["id"], "submission_id")
    upload, trigger = observation["upload"], observation["trigger"]
    if expected["kind"] == "submission":
        if upload is not None or trigger is not None or submission["id"] != expected["remote_id"]:
            raise ValueError("live selection submission differs from the tracked remote ID")
        return
    if not isinstance(upload, dict) or set(upload) != _UPLOAD_FIELDS or upload["id"] != expected["remote_id"]:
        raise ValueError("live selection upload differs from the tracked remote ID")
    slots = upload["assigned_model_slots"]
    if (upload["model_id"] != expected["model_id"]
            and (not isinstance(slots, list) or expected["model_id"] not in slots)):
        raise ValueError("live selection upload does not belong to the tracked model")
    _identifier(submission["round_id"], "round_id")
    _identifier(submission["trigger_id"], "trigger_id")
    if (not isinstance(trigger, dict) or set(trigger) != _TRIGGER_FIELDS
            or (trigger["id"], trigger["round_id"], trigger["submission_id"])
            != (submission["trigger_id"], submission["round_id"], submission["id"])):
        raise ValueError("live selection upload trigger does not match the observed submission and round")


def _latest_reconciliation(connection, request_id, observation_id):
    rows = connection.execute(
        "SELECT observation_id, observation, created_at FROM deployment_observations WHERE request_id = ? ORDER BY rowid DESC",
        (request_id,),
    )
    for latest_id, encoded, created_at in rows:
        observation = json.loads(encoded)
        if isinstance(observation, dict) and observation.get("version") == _REMOTE_OBSERVATION_VERSION:
            if latest_id == observation_id:
                return observation, created_at
            break
    raise ValueError("live selection requires the latest observation for the tracked request")


def _prepare(selections, model_id, event_id, expected_previous, request_id, observation_id, review_evidence_sha256):
    for name, value in (("model_id", model_id), ("event_id", event_id), ("request_id", request_id), ("observation_id", observation_id)):
        _identifier(value, name)
    if expected_previous is not None:
        _identifier(expected_previous, "expected_previous")
    if not _hash(review_evidence_sha256):
        raise ValueError("live selection requires a review evidence SHA-256 digest")
    connection = selections.connection
    authority = connection.execute("SELECT public_key FROM live_selection_authorities WHERE model_id = ?", (model_id,)).fetchone()
    if authority is None:
        raise ValueError("live selection requires a registered operator key")
    key, = authority
    key_sha256 = hashlib.sha256(key.encode("ascii")).hexdigest()
    identity = {"request_id": request_id, "observation_id": observation_id, "review_evidence_sha256": review_evidence_sha256,
                "operator_public_key_sha256": key_sha256}
    recorded = selections.get_event(event_id)
    if recorded is not None:
        evidence = dict(recorded["evidence"])
        evidence.pop("operator_signature", None)
        if (recorded["role"], recorded["scope"], recorded["previous_event_id"]) != (ROLE, model_id, expected_previous) or any(
                evidence.get(field) != value for field, value in identity.items()):
            raise ValueError("live selection event ID already has different content")
        return key, evidence, recorded
    request = _request(connection, model_id, request_id)
    current = selections.current(ROLE, model_id)
    if (current["event_id"] if current else None) != expected_previous:
        raise ValueError("live selection predecessor is stale")
    if current is not None and request["round_number"] < current["evidence"]["round_number"]:
        raise ValueError("live selection round precedes the current champion")
    observation, created_at = _latest_reconciliation(connection, request_id, observation_id)
    _check_observation(observation, request)
    fields = ("round_number", "candidate_id", "package_sha256", "holdout_query_id", "remote_id")
    evidence = {**identity, **{name: request[name] for name in fields}, "request_sha256": _digest(request),
                "observation_sha256": _digest({"observation_id": observation_id, "request_id": request_id,
                                              "created_at": created_at, "observation": observation}),
                "remote_kind": observation["kind"], "submission": observation["submission"],
                "expected_tickers": observation["expected_tickers"]}
    return key, evidence, None


def _payload(model_id, event_id, expected_previous, evidence):
    statement = {"version": 1, "role": ROLE, "scope": model_id, "event_id": event_id,
                 "previous_event_id": expected_previous, "evidence": evidence}
    return (_json(statement) + "\n").encode("utf-8")


def appointment_payload(selections, *, model_id, event_id, expected_previous, request_id, observation_id, review_evidence_sha256):
    """運用者がパッケージと照合結果を確認するための署名対象を返す。"""
    connection = selections.connection
    owns_snapshot = not connection.in_transaction
    if owns_snapshot:
        connection.execute("BEGIN")
    try:
        _, evidence, _ = _prepare(selections, model_id, event_id, expected_previous, request_id, observation_id, review_evidence_sha256)
        return _payload(model_id, event_id, expected_previous, evidence)
    finally:
        if owns_snapshot:
            connection.execute("ROLLBACK")


def appoint(selections, *, model_id, event_id, expected_previous, request_id, observation_id, review_evidence_sha256, signature):
    """照合済みの署名を記録し、指定したモデルのライブ参照を更新する。"""
    if not isinstance(signature, str):
        raise ValueError("invalid live selection signature encoding")
    signature = signature.replace("\r\n", "\n").strip()
    connection = selections.connection
    connection.execute("BEGIN IMMEDIATE")
    try:
        key, evidence, recorded = _prepare(selections, model_id, event_id, expected_previous,
                                           request_id, observation_id, review_evidence_sha256)
        ssh_signatures.verify(key, _payload(model_id, event_id, expected_previous, evidence), signature,
                              namespace=NAMESPACE, principal=PRINCIPAL)
        signed = {**evidence, "operator_signature": signature}
        if recorded is None:
            recorded = selections._append(ROLE, model_id, event_id, expected_previous, signed)
        elif recorded["evidence"] != signed:
            raise ValueError("live selection event ID already has different content")
        connection.execute("COMMIT")
        return recorded
    except Exception:
        connection.execute("ROLLBACK")
        raise
