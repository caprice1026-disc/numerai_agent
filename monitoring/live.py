"""Numerai の読み取り応答から提出状態とスコアの成熟状況を整理する。"""

from datetime import datetime, timezone
from decimal import Decimal
import math

from deployment.numerai import read_model_state
from registry.store import _identifier


def _timestamp(value):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("invalid timestamp") from exc
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamps must include a timezone")
    return value.astimezone(timezone.utc)


def _json_safe(value):
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("non-finite API value")
        return value
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("non-finite API value")
        return str(value)
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            return value.isoformat()
        return _timestamp(value).isoformat()
    if isinstance(value, list):
        return [_json_safe(item) for item in value]
    if isinstance(value, dict) and all(isinstance(key, str) for key in value):
        return {key: _json_safe(item) for key, item in value.items()}
    raise ValueError("unsupported API value")


def summarize(state, rounds, scores, model_id, round_number, expected_tickers, observed_at):
    """API 応答の範囲でのみ状態を表し、候補や銘柄集合の一致を推測しない。"""
    _identifier(model_id, "model_id")
    if type(round_number) is not int or round_number <= 0:
        raise ValueError("round_number must be positive")
    if expected_tickers is not None and (type(expected_tickers) is not int or expected_tickers <= 0):
        raise ValueError("expected_tickers must be a positive integer or None")
    observed_at = _timestamp(observed_at)
    if (not isinstance(state, dict) or state.get("model_id") != model_id
            or type(state.get("current_round")) is not int or state["current_round"] <= 0
            or not isinstance(state.get("uploads"), list) or not isinstance(state.get("submissions"), list)
            or not isinstance(rounds, list) or not isinstance(scores, list)):
        raise ValueError("monitor response is incomplete")
    if any(not isinstance(row, dict) or type(row.get("number")) is not int or row["number"] != round_number for row in rounds):
        raise ValueError("invalid round response")
    matching = [row for row in rounds if row["number"] == round_number]
    if len(matching) > 1:
        raise ValueError("duplicate round response")
    round_info = matching[0] if matching else None
    if round_info is not None:
        if not isinstance(round_info.get("id"), str) or not round_info["id"]:
            raise ValueError("round ID is missing")
        if round_info.get("resolvedGeneral") is not None and type(round_info["resolvedGeneral"]) is not bool:
            raise ValueError("invalid round resolved flag")
        if (round_info.get("target") is not None
                and (not isinstance(round_info["target"], str) or not round_info["target"].strip())):
            raise ValueError("invalid round target")
        if (not isinstance(round_info.get("roundScoreConfigs"), list)
                or any(not isinstance(item, dict) for item in round_info["roundScoreConfigs"])):
            raise ValueError("round score configurations are missing")
        for name in ("openTime", "closeTime", "scoreTime", "resolveTime"):
            if round_info.get(name) is not None:
                _timestamp(round_info[name])
    selected, uncertain = [], False
    for submission in state["submissions"]:
        if not isinstance(submission, dict) or not isinstance(submission.get("id"), str) or not submission["id"]:
            raise ValueError("invalid submission record")
        flag = submission.get("selected")
        if flag is not None and type(flag) is not bool:
            raise ValueError("invalid selected flag")
        round_data = submission.get("round")
        number = round_data.get("number") if isinstance(round_data, dict) else None
        if number is not None and (type(number) is not int or number <= 0):
            raise ValueError("invalid submission round")
        if number == round_number:
            if flag is True:
                selected.append(submission)
            elif flag is None:
                uncertain = True
        elif number is None and flag is not False:
            uncertain = True
    if len(selected) > 1:
        selection = "ambiguous"
    elif uncertain:
        selection = "unknown"
    elif selected:
        selection = "selected"
    else:
        selection = "not_observed"
    chosen = selected[0] if selection == "selected" else None
    coverage = "unknown"
    if chosen is not None:
        accepted, submitted = chosen.get("tickersAcceptedCount"), chosen.get("tickersSubmittedCount")
        for value in (accepted, submitted):
            if value is not None and (type(value) is not int or value < 0):
                raise ValueError("invalid ticker count")
        if accepted is not None and submitted is not None:
            if accepted > submitted:
                coverage = "inconsistent"
            elif expected_tickers is not None:
                coverage = "counts_match" if accepted == submitted == expected_tickers else "counts_mismatch"
    relevant, unattributed = [], 0
    for item in scores:
        if not isinstance(item, dict) or type(item.get("roundNumber")) is not int or item["roundNumber"] <= 0:
            raise ValueError("invalid score record")
        if item["roundNumber"] != round_number:
            continue
        submission_id = item.get("submissionId")
        if not isinstance(submission_id, str) or not submission_id:
            unattributed += 1
            continue
        if chosen is None or submission_id != chosen["id"]:
            continue
        if round_info is not None and item.get("roundId") != round_info["id"]:
            raise ValueError("score round ID does not match")
        resolved = item.get("resolved")
        if resolved is not None and type(resolved) is not bool:
            raise ValueError("invalid score resolved flag")
        value = item.get("value")
        if value is not None:
            if isinstance(value, Decimal):
                valid_value = value.is_finite()
            elif type(value) is int:
                valid_value = True
            else:
                valid_value = type(value) is float and math.isfinite(value)
            if not valid_value:
                raise ValueError("invalid score value")
        display_name, score_version = item.get("displayName"), item.get("version")
        score_day = item.get("day")
        if score_day is not None and (type(score_day) is not int or score_day < 0):
            raise ValueError("invalid score day")
        identity_known = (isinstance(display_name, str) and bool(display_name.strip())
                          and isinstance(score_version, str) and bool(score_version.strip()) and score_day is not None)
        status = "unknown"
        if value is not None and identity_known and resolved is False and (round_info is None or round_info.get("resolvedGeneral") is not True):
            status = "provisional"
        elif value is not None and identity_known and resolved is True and round_info is not None:
            resolve_time = round_info.get("resolveTime")
            if (round_info.get("resolvedGeneral") is True and resolve_time is not None
                    and observed_at >= _timestamp(resolve_time)):
                status = "resolved_record"
        relevant.append({"status": status, "metric_identity": "reported" if identity_known else "unknown",
                         "final_score": "unverified", "score_config_match": "unverified",
                         "record": _json_safe(item)})
    return {"version": "live-monitor-v1", "model_id": model_id, "round_number": round_number,
            "current_round": state["current_round"], "observed_at": observed_at.isoformat(),
            "observation_scope": "read-only API responses are not an atomic snapshot",
            "decimal_encoding": "decimal.Decimal values are preserved as strings",
            "timezone_handling": "timezone-free API datetimes are preserved without an inferred timezone",
            "selection": selection, "selected_submission": _json_safe(chosen), "coverage": coverage,
            "expected_tickers": expected_tickers, "round": _json_safe(round_info),
            "scores": relevant, "score_history_complete": False, "unattributed_score_count": unattributed,
            "uploads": _json_safe(state["uploads"]), "candidate_package_match": "unverified"}


def read_round(api, model_id, round_number, expected_tickers=None):
    """現在の読み取り応答を収集する。API に write は行わない。"""
    _identifier(model_id, "model_id")
    if type(round_number) is not int or round_number <= 0:
        raise ValueError("round_number must be positive")
    if expected_tickers is not None and (type(expected_tickers) is not int or expected_tickers <= 0):
        raise ValueError("expected_tickers must be a positive integer or None")
    state = read_model_state(api, model_id)
    rounds = api.list_rounds(number=round_number, limit=2)
    lookback = max(1, min(512, state["current_round"] - round_number + 2))
    scores = api.submission_scores(model_id, last_n_rounds=lookback, distinct_on_round=False)
    result = summarize(state, rounds, scores, model_id, round_number, expected_tickers, datetime.now(timezone.utc))
    result["score_lookback_rounds"] = lookback
    result["score_history_complete"] = False
    return result


def record_round(ledger, request_id, observation_id, report):
    """モデル、ラウンド、固定済みの銘柄数を照合して観測を保存する。"""
    request = ledger.get_request(request_id)
    if (not isinstance(report, dict) or report.get("version") != "live-monitor-v1"
            or report.get("model_id") != request["model_id"] or report.get("round_number") != request["round_number"]):
        raise ValueError("observation does not match deployment request")
    expected = request["spec"].get("expected_tickers")
    if expected is not None:
        observed = report.get("expected_tickers")
        if type(expected) is not int or expected <= 0 or type(observed) is not int or observed != expected:
            raise ValueError("observation expected_tickers does not match deployment request")
    ledger.record_observation(request_id, observation_id, report)
