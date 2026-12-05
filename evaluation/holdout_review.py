"""独立評価者の署名を凍結候補とHoldout照会へ結び付ける。"""

import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3

from evaluation.holdout import _hash, exposure_history_verified
from evaluation.holdout_release import normalize_label_release
from registry import ssh_signatures
from registry.store import _identifier, _json


NAMESPACE = "numerai-agent-holdout-review-v1"
PRINCIPAL = "numerai-holdout-reviewer"
EVIDENCE_FIELDS = {"point_in_time_sha256", "holdout_independence_sha256", "candidate_reproducibility_sha256"}


def _definition_sha256(value):
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _review_material(connection, query_id, evidence):
    _identifier(query_id, "query_id")
    if (not isinstance(evidence, dict) or set(evidence) != EVIDENCE_FIELDS
            or not all(_hash(value) for value in evidence.values())):
        raise ValueError("independent review requires the three evidence digests")
    owns_snapshot = not connection.in_transaction
    if owns_snapshot:
        connection.execute("BEGIN")
    try:
        row = connection.execute(
            "SELECT q.candidate_id, q.cohort_id, c.definition, i.exposure_id, s.definition, d.definition FROM holdout_queries q "
            "JOIN holdout_cohorts c ON c.cohort_id = q.cohort_id "
            "LEFT JOIN holdout_invalidated i ON i.cohort_id = q.cohort_id "
            "LEFT JOIN holdout_scoring_inputs s ON s.cohort_id = q.cohort_id "
            "LEFT JOIN holdout_isolation_config d ON d.cohort_id = q.cohort_id WHERE q.query_id = ?", (query_id,)
        ).fetchone()
        if row is None or row[3] is not None:
            raise ValueError("independent review requires a registered and unexposed holdout query")
        candidate_id, cohort_id, definition, _, scoring_definition, isolation_definition = row
        cohort = json.loads(definition)
        if (not isinstance(cohort, dict) or not _hash(candidate_id) or not _hash(cohort.get("policy_sha256"))
                or not _hash(cohort.get("dataset_sha256"))):
            raise ValueError("independent review requires a frozen candidate and holdout policy")
        if not exposure_history_verified(connection, cohort_id, cohort):
            raise ValueError("cohort exposure history is unverified")
    finally:
        if owns_snapshot:
            connection.execute("ROLLBACK")
    if scoring_definition is None or isolation_definition is None:
        raise ValueError("independent review requires frozen holdout scoring and isolation settings")
    scoring, isolation = json.loads(scoring_definition), json.loads(isolation_definition)
    if (not isinstance(scoring, dict) or not isinstance(isolation, dict) or not _hash(scoring.get("baseline_sha256"))
            or scoring.get("dataset_sha256") != cohort.get("dataset_sha256")):
        raise ValueError("independent review requires valid frozen holdout inputs")
    release = scoring.get("label_release")
    if normalize_label_release(cohort, release) != release:
        raise ValueError("independent review requires canonical holdout label release evidence")
    registered_key = isolation.get("review_public_key")
    if registered_key is None:
        raise ValueError("independent review requires a registered reviewer public key")
    ssh_signatures.validate_ed25519_public_key(registered_key)
    statement = {"version": 1, "approved": True, "candidate_id": candidate_id, "query_id": query_id,
                 "cohort_id": cohort_id, "cohort_sha256": _definition_sha256(cohort),
                 "policy_sha256": cohort["policy_sha256"], "scoring_sha256": _definition_sha256(scoring),
                 "isolation_sha256": _definition_sha256(isolation), "evidence": evidence}
    return (_json(statement) + "\n").encode("utf-8"), registered_key, candidate_id


def review_payload(connection, query_id, evidence):
    """登録済みの照会から、独立評価者が署名する承認資料を構成する。"""
    message, _, _ = _review_material(connection, query_id, evidence)
    return message


def verify_review(connection, query_id, evidence, public_key, signature):
    """採点receiptが参照する、署名済みレビューの情報を返す。"""
    message, registered_key, candidate_id = _review_material(connection, query_id, evidence)
    if public_key is not None and (not isinstance(public_key, str) or public_key != registered_key):
        raise ValueError("reviewer public key differs from the registered reviewer public key")
    if not isinstance(signature, str):
        raise ValueError("invalid reviewer signature encoding")
    signature = signature.replace("\r\n", "\n").strip()
    ssh_signatures.verify(registered_key, message, signature, namespace=NAMESPACE, principal=PRINCIPAL)
    return {"candidate_id": candidate_id, "approved": True,
            "receipt_sha256": hashlib.sha256(message).hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database")
    parser.add_argument("query_id")
    parser.add_argument("evidence")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("prepare").add_argument("payload")
    verification = actions.add_parser("verify")
    verification.add_argument("trusted_public_key")
    verification.add_argument("signature")
    args = parser.parse_args()
    try:
        evidence = json.loads(Path(args.evidence).read_bytes())
        database = Path(args.database).resolve(strict=True).as_uri() + "?mode=ro"
        with closing(sqlite3.connect(database, uri=True)) as connection:
            if args.action == "prepare":
                message = review_payload(connection, args.query_id, evidence)
                with Path(args.payload).open("xb") as stream:
                    stream.write(message)
            else:
                public_key = " ".join(Path(args.trusted_public_key).read_text(encoding="utf-8").split()[:2])
                signature = Path(args.signature).read_text(encoding="ascii")
                print(_json(verify_review(connection, args.query_id, evidence, public_key, signature)))
    except (OSError, ValueError, sqlite3.Error, RuntimeError) as exc:
        parser.exit(1, f"independent review {args.action} failed: {exc}\n")


if __name__ == "__main__":
    main()
