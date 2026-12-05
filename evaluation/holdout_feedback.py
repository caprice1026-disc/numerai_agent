"""評価側で照会を再検証し、研究側へ渡せる合否だけを記録する。"""

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import tempfile

from evaluation.holdout import _hash, evaluate_gate
from evaluation.holdout_replay import verify_metrics
from evaluation.isolated_holdout import IsolatedHoldoutScoring
from registry.store import Registry, _identifier, _json, _now


def authorize_feedback(scoring, query_id, candidate_id):
    """評価台帳に公開の認可を残してから、研究用の合否を返す。"""
    _identifier(query_id, "query_id")
    if not _hash(candidate_id):
        raise ValueError("feedback requires the expected candidate ID")
    connection = scoring.connection
    connection.execute("BEGIN IMMEDIATE")
    try:
        row = connection.execute(
            "SELECT q.candidate_id, q.decision, r.receipt_json, r.sha256 FROM holdout_queries q "
            "JOIN holdout_receipts r ON r.query_id = q.query_id WHERE q.query_id = ? AND q.state = 'completed'",
            (query_id,),
        ).fetchone()
        if row is None or row[0] != candidate_id or row[1] not in ("pass", "fail"):
            raise ValueError("feedback requires a completed query for the expected candidate")
        _, decision, receipt_json, receipt_sha = row
        scoring.verify(query_id, candidate_id)
        verify_metrics(scoring, query_id)
        receipt = json.loads(receipt_json)
        result = evaluate_gate(receipt["cohort"], candidate_id, receipt["policy"], receipt["review"], receipt["metrics"])
        if receipt["candidate_id"] != candidate_id or result["decision"] != decision or receipt["decision"] != decision:
            raise ValueError("feedback decision differs from the verified evaluation")
        payload = (_json({"version": 1, "candidate_id": candidate_id, "decision": decision}) + "\n").encode("utf-8")
        digest = hashlib.sha256(payload).hexdigest()
        connection.execute("""CREATE TABLE IF NOT EXISTS holdout_feedback_releases (
            query_id TEXT PRIMARY KEY REFERENCES holdout_queries(query_id),
            receipt_sha256 TEXT NOT NULL, feedback_sha256 TEXT NOT NULL, authorized_at TEXT NOT NULL
        )""")
        connection.execute("INSERT OR IGNORE INTO holdout_feedback_releases VALUES (?, ?, ?, ?)",
                           (query_id, receipt_sha, digest, _now()))
        existing = connection.execute(
            "SELECT receipt_sha256, feedback_sha256 FROM holdout_feedback_releases WHERE query_id = ?", (query_id,),
        ).fetchone()
        if existing != (receipt_sha, digest):
            raise ValueError("feedback authorization already differs")
        connection.execute("COMMIT")
    except BaseException:
        connection.execute("ROLLBACK")
        raise
    return payload


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("query_id")
    parser.add_argument("candidate_id")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        database = args.database.resolve(strict=True)
        with closing(Registry(database)) as registry:
            payload = authorize_feedback(IsolatedHoldoutScoring(registry), args.query_id, args.candidate_id)
        with tempfile.TemporaryDirectory(prefix=".holdout-feedback-", dir=args.output.parent) as directory:
            temporary = Path(directory) / "feedback.json"
            temporary.write_bytes(payload)
            try:
                os.link(temporary, args.output)
            except FileExistsError:
                if (args.output.is_symlink() or not args.output.is_file()
                        or args.output.stat().st_size != len(payload) or args.output.read_bytes() != payload):
                    raise ValueError("existing feedback output differs")
    except Exception:
        parser.exit(1, "holdout feedback unavailable\n")


if __name__ == "__main__":
    main()
