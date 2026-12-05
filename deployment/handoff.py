"""提出準備の引き渡し証明をラベル無しで検証する。"""

import argparse
import hashlib
import json
from pathlib import Path
import re

from registry import ssh_signatures
from registry.store import _identifier, _json


NAMESPACE = "numerai-agent-deployment-handoff-v1"
PRINCIPAL = "numerai-deployment-evaluator"
_DIGEST_FIELDS = ("candidate_id", "package_sha256", "spec_sha256", "holdout_receipt_sha256", "scoring_proof_sha256")
_STATEMENT_FIELDS = {"version", "scope", "request_id", "model_id", "round_number", "holdout_query_id", *_DIGEST_FIELDS}


def _validate_destination(request_id, model_id, round_number):
    _identifier(request_id, "request_id")
    _identifier(model_id, "model_id")
    if type(round_number) is not int or round_number <= 0:
        raise ValueError("round_number must be a positive integer")


def handoff_payload(statement) -> bytes:
    """提出先と証拠ハッシュを固定した署名対象を返す。"""
    if not isinstance(statement, dict) or set(statement) != _STATEMENT_FIELDS:
        raise ValueError("invalid deployment handoff statement fields")
    if type(statement["version"]) is not int or statement["version"] != 1 or statement["scope"] != "deployment_preparation":
        raise ValueError("invalid deployment handoff version or scope")
    _validate_destination(statement["request_id"], statement["model_id"], statement["round_number"])
    _identifier(statement["holdout_query_id"], "holdout_query_id")
    for field in _DIGEST_FIELDS:
        value = statement[field]
        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
            raise ValueError(f"{field} must be a lowercase SHA-256 digest")
    return (_json(statement) + "\n").encode("utf-8")


def verify_handoff(payload: bytes, public_key: str, signature: str, package_path, *, request_id, model_id, round_number) -> dict:
    """受け取り側の提出先と署名、パッケージの内容が一致することを確認する。"""
    _validate_destination(request_id, model_id, round_number)
    if not isinstance(payload, bytes):
        raise ValueError("deployment handoff payload must be bytes")
    try:
        statement = json.loads(payload)
    except ValueError as exc:
        raise ValueError("invalid deployment handoff JSON") from exc
    if handoff_payload(statement) != payload:
        raise ValueError("deployment handoff payload is not canonical")
    for field, expected in (("request_id", request_id), ("model_id", model_id), ("round_number", round_number)):
        if statement[field] != expected:
            raise ValueError(f"deployment handoff {field} differs from the expected value")
    if not isinstance(signature, str):
        raise ValueError("invalid deployment handoff signature encoding")
    ssh_signatures.verify(public_key, payload, signature.replace("\r\n", "\n").strip(),
                          namespace=NAMESPACE, principal=PRINCIPAL)
    digest = hashlib.sha256()
    with Path(package_path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    if digest.hexdigest() != statement["package_sha256"]:
        raise ValueError("deployment handoff package SHA-256 differs from the signed statement")
    return statement


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("payload", type=Path)
    parser.add_argument("signature", type=Path)
    parser.add_argument("trusted_public_key", type=Path)
    parser.add_argument("package_path", type=Path)
    parser.add_argument("request_id")
    parser.add_argument("model_id")
    parser.add_argument("round_number", type=int)
    args = parser.parse_args()
    try:
        key = args.trusted_public_key.read_text(encoding="utf-8").strip()
        if len(key.splitlines()) != 1:
            raise ValueError("trusted public key file must have one OpenSSH public key")
        result = verify_handoff(args.payload.read_bytes(), " ".join(key.split()[:2]),
                                args.signature.read_text(encoding="ascii"), args.package_path,
                                request_id=args.request_id, model_id=args.model_id, round_number=args.round_number)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"deployment handoff verification failed: {exc}\n")
    print(_json(result))


if __name__ == "__main__":
    main()
