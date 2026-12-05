"""再照合した隔離比較を、評価者の署名で台帳に確定する。"""

import argparse
from contextlib import closing
import hashlib
import json
import math
from pathlib import Path
import sqlite3

from meta_research import shadow
from meta_research.selection_audit import _reconcile
from meta_research.selection_run import METHODS, _check_evaluation_backend
from meta_research.suite_ledger import SuiteLedger, _digest, _read
from registry.store import _json


USAGE_FIELDS = ("response_id", "input_tokens", "output_tokens", "total_tokens")


def _unique_object(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("independent usage evidence contains duplicate fields")
    return values


def _usage_sha256(path, study_id, stage, rows):
    raw = Path(path).read_bytes()
    claimed = json.loads(raw, object_pairs_hook=_unique_object)
    if not isinstance(claimed, dict) or not isinstance(claimed.get("responses"), list):
        raise ValueError("independent usage evidence requires a response list")
    responses = claimed["responses"]
    if any(not isinstance(response, dict) or not isinstance(response.get("response_id"), str) for response in responses):
        raise ValueError("independent usage evidence requires a response ID for each record")
    expected = [{field: row["provider_usage"][field] for field in USAGE_FIELDS} for row in rows]
    expected.sort(key=lambda response: response["response_id"])
    claimed["responses"] = sorted(responses, key=lambda response: response["response_id"])
    if _json(claimed) != _json({"version": 1, "study_id": study_id, "stage": stage, "complete": True, "responses": expected}):
        raise ValueError("independent usage evidence does not cover the exact recorded responses and usage")
    return hashlib.sha256(raw).hexdigest()


def _file_sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        data = stream.read(64 * 1024)
        if not data:
            raise ValueError("an evaluator evidence file is empty")
        while data:
            digest.update(data)
            data = stream.read(64 * 1024)
    return digest.hexdigest()


def _evaluation_material(database, study_id, pack, context, directory, *, stage, usage, boundary, independent_suite):
    if not isinstance(context, dict):
        raise ValueError("evaluation requires the registered context")
    _check_evaluation_backend(context)
    audit, reservation, rows = _reconcile(database, study_id, pack, context, directory, stage=stage, allow_recorded=True)
    proof = {"scoring_sha256": _digest(audit),
             "authoritative_usage_sha256": _usage_sha256(usage, study_id, stage, rows),
             "execution_boundary_sha256": _file_sha256(boundary),
             "independent_suite_sha256": _file_sha256(independent_suite)}
    arms = {}
    for method in METHODS:
        observations = [{"task_id": row["task_id"], "seed": row["seed"], "success": row["success"],
                         "constraint_violation": False, "usage_complete": True,
                         "llm_tokens": row["provider_usage"]["total_tokens"],
                         "wall_seconds": math.ceil(row["wall_seconds"]), "trials": 1}
                        for row in rows if row["method"] == method]
        arms[method] = {"method_sha256": reservation["methods"][method], "conditions": reservation["conditions"],
                        "budget": reservation["budget"], "observations": observations}
    return reservation, arms, proof


def prepare_evaluation(database, study_id, pack, context, directory, *, stage, usage, boundary, independent_suite):
    """台帳を書き換えず、登録済みの評価者が署名する資料を再現する。"""
    reservation, arms, proof = _evaluation_material(database, study_id, pack, context, directory, stage=stage,
                                                     usage=usage, boundary=boundary, independent_suite=independent_suite)
    comparison = shadow.compare(reservation["suite"], arms["control"], arms["candidate"])
    with closing(SuiteLedger(database, read_only=True)) as ledger:
        ledger.connection.execute("BEGIN")
        message = ledger.evaluation_payload(study_id, stage, arms["control"], arms["candidate"], proof)
    return {"comparison": comparison, "proof": proof, "message": message}


def record_evaluation(database, study_id, pack, context, directory, signature, *, stage, usage, boundary, independent_suite):
    """保存資料を再照合し、署名と比較結果を一緒に確定する。"""
    _, arms, proof = _evaluation_material(database, study_id, pack, context, directory, stage=stage,
                                          usage=usage, boundary=boundary, independent_suite=independent_suite)
    with closing(SuiteLedger(database)) as ledger:
        return ledger.record_evaluation(study_id, stage, arms["control"], arms["candidate"], proof, signature)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database")
    parser.add_argument("study_id")
    parser.add_argument("cases")
    parser.add_argument("context")
    parser.add_argument("directory")
    parser.add_argument("--stage", required=True, choices=("selection", "confirmation"))
    parser.add_argument("--usage", required=True)
    parser.add_argument("--boundary", required=True)
    parser.add_argument("--independent-suite", required=True)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("prepare").add_argument("payload")
    actions.add_parser("record").add_argument("signature")
    args = parser.parse_args()
    try:
        evaluation = (args.database, args.study_id, _read(args.cases), _read(args.context), args.directory)
        evidence = {"stage": args.stage, "usage": args.usage, "boundary": args.boundary,
                    "independent_suite": args.independent_suite}
        if args.action == "prepare":
            prepared = prepare_evaluation(*evaluation, **evidence)
            with Path(args.payload).open("xb") as stream:
                stream.write(prepared["message"])
            result = prepared["comparison"]
            status = "prepared"
        else:
            signature = Path(args.signature).read_text(encoding="ascii")
            result = record_evaluation(*evaluation, signature, **evidence)
            status = "recorded"
    except (OSError, sqlite3.Error, ValueError) as exc:
        parser.exit(1, f"evaluation {args.action} failed: {exc}\n")
    print(_json({"status": status, "study_id": args.study_id, "stage": args.stage, "result_sha256": _digest(result),
                 "control": result["control"], "candidate": result["candidate"]}))


if __name__ == "__main__":
    main()
