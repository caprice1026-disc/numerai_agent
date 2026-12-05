"""Numeraiの読み取り応答を、台帳に記録済みの遠隔IDへ結び付ける。"""

import argparse
from contextlib import closing
from pathlib import Path
import sqlite3

from deployment.ledger import DeploymentLedger
from deployment.numerai import read_model_records
from registry.store import Registry, _json


def _text(value):
    if value is not None and (not isinstance(value, str) or not value.strip()):
        raise ValueError("invalid remote identifier or status")
    return value


def _index(rows):
    indexed = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("invalid remote record")
        remote_id = _text(row.get("id"))
        if remote_id is None or remote_id in indexed:
            raise ValueError("missing or duplicate remote record ID")
        indexed[remote_id] = row
    return indexed


def _round(record):
    value = record.get("round")
    if value is None:
        return None, None
    if not isinstance(value, dict):
        raise ValueError("invalid remote round")
    number = value.get("number")
    if number is not None and (type(number) is not int or number <= 0):
        raise ValueError("invalid remote round number")
    return number, _text(value.get("id"))


def _selected(record):
    selected = record.get("selected")
    if selected is not None and type(selected) is not bool:
        raise ValueError("invalid remote selected flag")
    return selected


def _submission(record):
    accepted, submitted = (record.get(key) for key in ("tickersAcceptedCount", "tickersSubmittedCount"))
    if any(value is not None and (type(value) is not int or value < 0) for value in (accepted, submitted)):
        raise ValueError("invalid remote ticker count")
    if accepted is not None and submitted is not None and accepted > submitted:
        raise ValueError("remote ticker counts are inconsistent")
    number, round_id = _round(record)
    return {"id": record["id"], "round_number": number, "round_id": round_id, "trigger_id": _text(record.get("triggerId")),
            "selected": _selected(record), "tickers_accepted": accepted, "tickers_submitted": submitted}


def _upload(record):
    slots = record.get("assignedModelSlots")
    if slots is not None and (not isinstance(slots, list) or any(_text(value) is None for value in slots)):
        raise ValueError("invalid assigned model slots")
    return {"id": record["id"], "model_id": _text(record.get("modelId")),
            "assigned_model_slots": sorted(slots) if slots is not None else None,
            "validation_status": _text(record.get("validationStatus")),
            "diagnostics_status": _text(record.get("diagnosticsStatus")),
            "trigger_status": _text(record.get("triggerStatus"))}


def _linked_submissions(upload, submissions):
    triggers = upload.get("triggers")
    if triggers is None:
        return {}
    if not isinstance(triggers, list):
        raise ValueError("invalid upload trigger records")
    indexed = _index(triggers)
    linked = {}
    for submission in submissions:
        trigger = indexed.get(_text(submission.get("triggerId")))
        if trigger is None:
            continue
        _, round_id = _round(submission)
        if (_text(trigger.get("computePickleUploadId")) == upload["id"]
                and _text(trigger.get("submissionId")) == submission["id"] and round_id is not None
                and _text(trigger.get("roundId")) == round_id):
            linked[submission["id"]] = {"id": trigger["id"], "round_id": round_id,
                                         "submission_id": submission["id"], "status": _text(trigger.get("status"))}
    return linked


def _summarize_submissions(linked, for_round, observation):
    selected = [row for row in linked if _selected(row) is True]
    if len(selected) > 1 or (not selected and len(linked) > 1):
        return "ambiguous"
    record = selected[0] if selected else linked[0]
    if selected and any(row["id"] != record["id"] and _selected(row) is not False for row in for_round):
        return "ambiguous"
    submission = _submission(record)
    observation["submission"] = submission
    if submission["selected"] is None:
        return "unverified_selection"
    if submission["selected"] is False:
        return "unselected"
    expected = observation["expected_tickers"]
    counts = (submission["tickers_accepted"], submission["tickers_submitted"])
    if expected is None or None in counts:
        return "unverified_coverage"
    return "selected_with_matching_counts" if counts == (expected, expected) else "counts_mismatch"


def reconcile(api, ledger, request_id, observation_id):
    """既知の遠隔IDに対応する読み取り観測を、送信状態を変えずに保存する。"""
    request = ledger.get_request(request_id)
    if request["state"] not in ("sending", "unknown", "tracking"):
        raise ValueError("request is not ready for remote observations")
    kind, expected = request["spec"].get("remote_kind"), request["spec"].get("expected_tickers")
    if kind not in ("upload", "submission") or (expected is not None and (type(expected) is not int or expected <= 0)):
        raise ValueError("deployment spec must identify the remote kind and optional expected ticker count")
    remote_id = _text(request["remote_id"])
    observation = {"version": "deployment-remote-v1", "model_id": request["model_id"],
                   "round_number": request["round_number"], "remote_id": remote_id, "kind": kind,
                   "expected_tickers": expected, "status": "unknown_remote_id", "upload": None, "trigger": None,
                   "submission": None}
    if remote_id is not None:
        state = read_model_records(api, request["model_id"])
        uploads, submissions = _index(state["uploads"]), _index(state["submissions"])
        round_numbers = {identity: _round(row)[0] for identity, row in submissions.items()}
        possible = [row for identity, row in submissions.items() if round_numbers[identity] in (None, request["round_number"])]
        observation["status"] = "not_observed"
        if kind == "submission" and remote_id in submissions:
            match = submissions[remote_id]
            observation["status"] = (_summarize_submissions([match], possible, observation)
                                     if round_numbers[remote_id] == request["round_number"] else "unverified_link")
        elif kind == "upload" and remote_id in uploads:
            upload = _upload(uploads[remote_id])
            observation["upload"] = upload
            observation["status"] = "unverified_link"
            if upload["model_id"] == request["model_id"] or request["model_id"] in (upload["assigned_model_slots"] or []):
                for_round = [row for row in possible if round_numbers[row["id"]] == request["round_number"]]
                linked = _linked_submissions(uploads[remote_id], for_round)
                if linked:
                    matches = [submissions[identity] for identity in linked]
                    observation["status"] = _summarize_submissions(matches, possible, observation)
                    if observation["submission"] is not None:
                        observation["trigger"] = linked[observation["submission"]["id"]]
    ledger.record_remote_observation(request_id, observation_id, observation)
    return observation


def main():
    from numerapi import NumerAPI

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database")
    parser.add_argument("request_id")
    parser.add_argument("observation_id")
    args = parser.parse_args()
    try:
        database = Path(args.database).resolve(strict=True)
        with closing(Registry(database)) as registry:
            report = reconcile(NumerAPI(verbosity="warning"), DeploymentLedger(registry), args.request_id, args.observation_id)
    except (OSError, sqlite3.Error, RuntimeError, ValueError) as exc:
        parser.exit(1, f"remote observation failed: {exc}\n")
    print(_json(report))


if __name__ == "__main__":
    main()
