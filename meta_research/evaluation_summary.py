"""署名済みの選択と確認を、同じ登録計画に照らして再集計する。"""

import argparse
from contextlib import closing
import json
import sqlite3

from meta_research import evaluator_attestation
from meta_research.shadow import _hash
from meta_research.suite_ledger import SuiteLedger, _comparison, _digest, _exposure_keys, _reservation
from registry.store import _json


STAGES = ("selection", "confirmation")
METHODS = ("control", "candidate")


def _signed_result(ledger, study_id, stage, plan, entry):
    evaluation, (challenge, encoded_result, encoded_attestation) = ledger._attestation_state(study_id, stage)
    if encoded_attestation is None:
        raise ValueError(f"{stage} requires a recorded evaluator attestation")
    attestation = json.loads(encoded_attestation)
    result = json.loads(encoded_result)
    if not isinstance(attestation, dict) or set(attestation) != {"proof", "signature"} or not isinstance(result, dict):
        raise ValueError(f"invalid stored {stage} comparison or attestation")
    proof = attestation["proof"]
    digest = _digest(result)
    message = evaluator_attestation.payload(study_id, stage, challenge, digest, proof)
    evaluator_attestation.verify(evaluation["public_key"], message, attestation["signature"])

    reservation = _reservation(plan, entry)
    arms = {method: {"method_sha256": reservation["methods"][method], "conditions": reservation["conditions"],
                     "budget": reservation["budget"], "observations": [row[method] for row in result["paired"]]}
            for method in METHODS}
    recalculated = _comparison(plan, entry, arms["control"], arms["candidate"], encoded_result)
    gain = recalculated["candidate"]["success_count"] - recalculated["control"]["success_count"]
    return {"control": recalculated["control"], "candidate": recalculated["candidate"], "candidate_gain": gain,
            "result_sha256": digest, "proof_sha256": _digest(proof)}, challenge


def _verify_registered_suites(ledger, plan):
    selected, confirmed = (plan["suites"][stage] for stage in STAGES)
    selected_keys, confirmed_keys = (_exposure_keys(entry["cases"]) for entry in (selected, confirmed))
    holdout = selected["suite"]["model_holdout_sha256"]
    keys = selected_keys | confirmed_keys
    if (selected_keys & confirmed_keys or confirmed["suite"]["model_holdout_sha256"] != holdout
            or any(digest == holdout for _, digest in keys) or not keys <= ledger._seen()):
        raise ValueError("registered suite separation or exposure records differ")


def summarize_evaluation(database, study_id):
    """両段階の値と署名を検証し、保護された課題を含まない集計を返す。"""
    if not _hash(study_id):
        raise ValueError("evaluation summary requires a registered study ID")
    try:
        with closing(SuiteLedger(database, read_only=True)) as ledger:
            ledger.connection.execute("BEGIN")
            plan, _ = ledger._plan(study_id, "selection")
            if plan["version"] != 2 or "evaluation" not in plan:
                raise ValueError("study has no preregistered evaluator attestation policy")
            stages = {name: (reserved, completed) for name, reserved, completed in ledger.connection.execute(
                "SELECT stage, reserved_at, completed_at FROM stages WHERE study_id=?", (study_id,))}
            if set(stages) != set(STAGES) or not all(all(times) for times in stages.values()):
                raise ValueError("evaluation summary requires completed selection and confirmation")
            _verify_registered_suites(ledger, plan)
            outcomes, challenges = {}, set()
            for stage in STAGES:
                outcomes[stage], challenge = _signed_result(ledger, study_id, stage, plan, plan["suites"][stage])
                challenges.add(challenge)
            if len(challenges) != len(STAGES):
                raise ValueError("evaluation stages share a reservation challenge")
            minimum = plan["evaluation"]["minimum_candidate_gain"]
            selected = outcomes["selection"]
            if selected["candidate_gain"] < minimum or any(not selected[method]["constraint_clean"] for method in METHODS):
                raise ValueError("stored selection did not meet the registered confirmation gate")
    except (OSError, sqlite3.Error, KeyError, IndexError, TypeError) as exc:
        raise ValueError("signed evaluation evidence could not be read") from exc
    return {"version": 1, "study_id": study_id, "status": "verified", "eligible": False,
            "minimum_candidate_gain": minimum, **outcomes}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database")
    parser.add_argument("study_id")
    args = parser.parse_args()
    try:
        result = summarize_evaluation(args.database, args.study_id)
    except ValueError as exc:
        parser.exit(1, f"evaluation summary failed: {exc}\n")
    print(_json(result))


if __name__ == "__main__":
    main()
