"""発行時点の提出準備を評価環境で確認し、署名対象を生成する。"""

import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3

from deployment.handoff import handoff_payload
from deployment.provenance import VerifiedDeploymentLedger
from registry.store import Registry, _identifier, _json


def build_handoff(ledger: VerifiedDeploymentLedger, request_id: str) -> bytes:
    """評価台帳を更新せず、提出準備を確認する。"""
    _identifier(request_id, "request_id")
    connection = ledger.connection
    connection.execute("BEGIN")
    try:
        request = ledger.get_request(request_id)
        if request["state"] != "prepared" or request["remote_id"] is not None:
            raise ValueError("deployment request is not prepared for handoff")
        candidate_id = request["candidate_id"]
        query_id = request["holdout_query_id"]
        ledger._check_holdout(candidate_id, query_id)
        ledger._check_package(candidate_id, request["package_sha256"])
        row = connection.execute(
            "SELECT q.receipt_sha256, p.sha256 FROM holdout_queries q "
            "JOIN holdout_scoring_proofs p ON p.query_id = q.query_id WHERE q.query_id = ?",
            (query_id,),
        ).fetchone()
        if row is None:
            raise ValueError("deployment handoff holdout evidence is missing")
        return handoff_payload({
            "version": 1,
            "scope": "deployment_preparation",
            "request_id": request_id,
            "model_id": request["model_id"],
            "round_number": request["round_number"],
            "candidate_id": candidate_id,
            "holdout_query_id": query_id,
            "package_sha256": request["package_sha256"],
            "spec_sha256": hashlib.sha256(_json(request["spec"]).encode("utf-8")).hexdigest(),
            "holdout_receipt_sha256": row[0],
            "scoring_proof_sha256": row[1],
        })
    finally:
        connection.execute("ROLLBACK")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("request_id")
    parser.add_argument("reviewer_public_key", type=Path)
    parser.add_argument("review_evidence", type=Path)
    parser.add_argument("review_signature", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        database = args.database.resolve(strict=True).as_uri() + "?mode=ro"
        key = args.reviewer_public_key.read_text(encoding="utf-8").strip()
        if len(key.splitlines()) != 1:
            raise ValueError("reviewer public key file must have one OpenSSH public key")
        registry = Registry.__new__(Registry)
        registry.connection = sqlite3.connect(database, uri=True, timeout=30, isolation_level=None)
        with closing(registry):
            ledger = VerifiedDeploymentLedger(
                registry,
                review_public_key=" ".join(key.split()[:2]),
                review_evidence=json.loads(args.review_evidence.read_bytes()),
                review_signature=args.review_signature.read_text(encoding="ascii"),
            )
            payload = build_handoff(ledger, args.request_id)
        with args.output.open("xb") as stream:
            stream.write(payload)
    except (OSError, ValueError, sqlite3.Error, RuntimeError) as exc:
        parser.exit(1, f"deployment handoff preparation failed: {exc}\n")


if __name__ == "__main__":
    main()
