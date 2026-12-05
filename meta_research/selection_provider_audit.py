"""研究手順の生成記録と予約額を、保存済みの台帳から読み取り専用で照合する。"""

from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3

from meta_research.shadow import _hash
from meta_research.suite_ledger import _digest
from registry.store import _json


_METHODS = ("control", "candidate")
_USAGE = ("input_tokens", "output_tokens", "total_tokens")
_RESULT_KEYS = {*_USAGE, "response_id", "status", "input_count", "output_limit", "request_sha256", "answer_sha256"}


def _records(connection, query):
    records = list(connection.execute(query))
    indexed = {row[0]: row for row in records}
    if len(indexed) != len(records):
        raise ValueError("provider ledger contains duplicate records")
    return indexed


def _expected_slots(arms, observations):
    slots = {}
    pairs = {method: set() for method in arms}
    for entry in observations:
        method, task, seed = entry["method"], entry["task_id"], entry["seed"]
        if method not in arms or not isinstance(task, str) or not task.strip() or type(seed) is not int or seed < 0:
            raise ValueError("provider observation has an invalid trial identity")
        slot = _digest([arms[method], task, seed])
        if entry["provider_slot"] != slot or slot in slots:
            raise ValueError("provider observation has a wrong or repeated slot")
        slots[slot] = entry
        pairs[method].add((task, seed))
    if not slots or pairs["control"] != pairs["candidate"]:
        raise ValueError("provider observations do not pair both arms")
    return slots


def _completed_result(attempt, entry, slot, arm, output_limit):
    if (attempt["idempotency_key"] != slot or attempt["trial_id"] != arm or attempt["stage"] != "provider-request"
            or attempt["status"] != "succeeded" or not attempt["ended_at"]):
        raise ValueError("provider attempt is not a completed request for its slot")
    result = json.loads(attempt["result"])
    if (not isinstance(result, dict) or set(result) != _RESULT_KEYS or result["status"] != "completed"
            or not isinstance(result["response_id"], str) or not result["response_id"].strip()
            or not _hash(result["request_sha256"]) or attempt["external_job_id"] != f"{slot}:{result['request_sha256']}"):
        raise ValueError("provider attempt receipt has an invalid identity or completion status")
    if (any(type(result[key]) is not int or result[key] < 0 for key in (*_USAGE, "input_count", "output_limit"))
            or result["input_count"] <= 0 or result["input_tokens"] != result["input_count"]
            or not 16 <= result["output_limit"] <= output_limit or result["output_tokens"] > result["output_limit"]
            or result["total_tokens"] != result["input_tokens"] + result["output_tokens"]):
        raise ValueError("provider receipt usage exceeds or differs from the request commitment")
    if _json(entry["provider_usage"]) != _json({"id": slot, **result}):
        raise ValueError("reported provider receipt differs from the ledger")
    if result["answer_sha256"] != _digest(entry["answer"]):
        raise ValueError("reported answer differs from the provider receipt")
    usage = entry["usage"]
    threads = usage["threads"]
    response_hash = hashlib.sha256(json.dumps([result["response_id"]], separators=(",", ":")).encode("utf-8")).hexdigest()
    if (type(usage["total_tokens"]) is not int or usage["total_tokens"] != result["total_tokens"]
            or not isinstance(threads, list) or len(threads) != 1 or type(threads[0]["response_count"]) is not int
            or threads[0]["response_count"] != 1 or usage["response_ids_sha256"] != response_hash
            or type(threads[0]["total_tokens"]) is not int or threads[0]["total_tokens"] != result["total_tokens"]
            or any(type(entry["sdk_usage"][scope][key]) is not int or entry["sdk_usage"][scope][key] != result[key]
                   for scope in ("last", "total") for key in _USAGE)):
        raise ValueError("provider receipt differs from the recorded SDK usage or response ID")
    return result


def _audit(connection, arms, slots, model, limits, output_limit):
    trials = _records(connection, "SELECT trial_id, definition FROM trials")
    budgets = _records(connection, "SELECT campaign_id, limits_json FROM budget_limits")
    if set(trials) != set(arms.values()) or set(budgets) != set(trials):
        raise ValueError("provider ledger does not contain exactly the study arms")
    definition = _json({"kind": "prompt-only response meter", "model": model, "output_limit": output_limit})
    if any(trials[arm]["definition"] != definition or budgets[arm]["limits_json"] != _json(limits) for arm in trials):
        raise ValueError("provider arm definition or budget differs from registration")

    attempts = _records(connection, "SELECT attempt_id, idempotency_key, trial_id, stage, status, external_job_id,"
                                   " result, ended_at FROM attempts")
    reservations = _records(connection, "SELECT reservation_id, campaign_id, reserved_json, actual_json FROM budget_reservations")
    observed = _records(connection, "SELECT reservation_id, bounds_json FROM budget_observations")
    evidence = _records(connection, "SELECT reservation_id, evidence_sha256, evidence_json FROM budget_evidence")
    if any(rows.keys() != slots.keys() for rows in (attempts, reservations, observed, evidence)):
        raise ValueError("provider attempts and budget records do not match the complete slot set")

    summary = {method: {"requests": 0, "observed_tokens": 0, "remaining": limits.copy()} for method in arms}
    response_ids = set()
    for slot, entry in slots.items():
        method = entry["method"]
        arm = arms[method]
        result = _completed_result(attempts[slot], entry, slot, arm, output_limit)
        if result["response_id"] in response_ids:
            raise ValueError("provider response ID was recorded for multiple slots")
        response_ids.add(result["response_id"])
        reserved = {"llm_tokens": result["input_count"] + result["output_limit"], "requests": 1}
        bounds = {"llm_tokens": result["total_tokens"], "requests": 1}
        record = {"bounds": bounds, "evidence": result}
        reservation = reservations[slot]
        if (reservation["campaign_id"] != arm or reservation["reserved_json"] != _json(reserved)
                or reservation["actual_json"] is not None or observed[slot]["bounds_json"] != _json(bounds)
                or evidence[slot]["evidence_json"] != _json(record) or evidence[slot]["evidence_sha256"] != _digest([slot, record])):
            raise ValueError("provider reservation or usage evidence differs from the completed request")
        totals = summary[method]
        totals["requests"] += 1
        totals["observed_tokens"] += bounds["llm_tokens"]
        for key, amount in reserved.items():
            totals["remaining"][key] -= max(amount, bounds[key])
        if any(value < 0 for value in totals["remaining"].values()):
            raise ValueError("provider arm exceeded its reserved budget")
    return summary


def audit_provider(path, study_id, arms, observations, *, model, token_budget, request_budget, output_limit,
                   stage="selection"):
    """両手順の全要求を照合し、観測量と予約を差し引いた残枠を返す。

    供給元による証明の検証は呼び出し側で行う。
    """
    if (stage not in ("selection", "confirmation") or not _hash(study_id)
            or arms != {method: f"{study_id}:{stage}:{method}" for method in _METHODS}
            or not isinstance(observations, list) or not isinstance(model, str) or not model.strip()
            or any(type(value) is not int or value <= 0 for value in (token_budget, request_budget, output_limit))
            or output_limit < 16):
        raise ValueError("invalid provider audit conditions")
    database = Path(path)
    if database.is_symlink() or not database.is_file():
        raise ValueError("provider ledger is unavailable")
    try:
        slots = _expected_slots(arms, observations)
        limits = {"llm_tokens": token_budget, "requests": request_budget}
        with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("BEGIN")
            return _audit(connection, arms, slots, model, limits, output_limit)
    except (OSError, sqlite3.Error, KeyError, IndexError, TypeError) as exc:
        raise ValueError("provider audit evidence could not be read") from exc
