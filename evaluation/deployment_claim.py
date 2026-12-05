"""提出側で検証した引き渡しを、保護台帳の現在の送信権に結び付ける。"""

import hashlib

from deployment.handoff import handoff_payload
from registry.store import _json


def claim_upload(ledger, statement, spec):
    """評価環境で証拠と要求を再検証し、一つの呼び出し元だけに送信権を返す。"""
    handoff_payload(statement)
    request_id = statement["request_id"]
    connection = ledger.connection
    connection.execute("BEGIN IMMEDIATE")
    try:
        request = ledger.get_request(request_id)
        expected = ("candidate_id", "holdout_query_id", "model_id", "round_number", "package_sha256")
        if (any(request[key] != statement[key] for key in expected) or not isinstance(spec, dict)
                or spec.get("remote_kind") != "upload" or _json(spec) != _json(request["spec"])
                or hashlib.sha256(_json(spec).encode()).hexdigest() != statement["spec_sha256"]):
            raise ValueError("upload claim differs from the verified deployment request")
        proof = connection.execute(
            "SELECT q.receipt_sha256, p.sha256 FROM holdout_queries q "
            "JOIN holdout_scoring_proofs p ON p.query_id = q.query_id WHERE q.query_id = ?",
            (request["holdout_query_id"],),
        ).fetchone()
        if proof != (statement["holdout_receipt_sha256"], statement["scoring_proof_sha256"]):
            raise ValueError("upload claim differs from the current holdout evidence")
        claimed = ledger._claim_send(request_id)
        connection.execute("COMMIT")
        return claimed
    except BaseException:
        connection.execute("ROLLBACK")
        raise
