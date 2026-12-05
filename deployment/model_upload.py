"""署名と送信権を照合し、モデルの登録を一度だけ試みる。"""

import hashlib
import json
from pathlib import Path
from uuid import UUID

from deployment.handoff import verify_handoff
from registry.store import _json


def canonical_uuid(value, field):
    try:
        if isinstance(value, str) and str(UUID(value)) == value:
            return value
    except ValueError:
        pass
    raise ValueError(f"{field} must be a canonical UUID")


def send_model_upload(authority, transport, payload, signature, public_key, package_path, request_spec, *,
                      request_id, model_id, round_number):
    """送信権の台帳と通信先を分け、登録IDだけを追跡開始として保存する。"""
    statement = verify_handoff(payload, public_key, signature, package_path, request_id=request_id,
                               model_id=model_id, round_number=round_number)
    if not isinstance(request_spec, dict) or request_spec.get("remote_kind") != "upload":
        raise ValueError("model upload requires a registered upload spec")
    encoded_spec = _json(request_spec).encode("utf-8")
    if hashlib.sha256(encoded_spec).hexdigest() != statement["spec_sha256"]:
        raise ValueError("model upload spec differs from the signed handoff")
    request_spec = json.loads(encoded_spec)
    canonical_uuid(model_id, "model_id")
    round_id = canonical_uuid(request_spec.get("round_id"), "round_id")
    data_version = canonical_uuid(request_spec.get("data_version_id"), "data_version_id")
    docker_image = canonical_uuid(request_spec.get("docker_image_id"), "docker_image_id")
    package = Path(package_path).read_bytes()
    digest = hashlib.sha256(package).hexdigest()
    if digest != statement["package_sha256"]:
        raise ValueError("model upload package changed since handoff verification")
    transport.check_round(round_number, round_id)
    if authority.claim_upload(statement, request_spec) is not True:
        return None
    upload_id = None
    try:
        filename, url = transport.authorize(model_id, digest + ".pkl")
        transport.put(url, package)
        transport.check_round(round_number, round_id)
        upload_id = canonical_uuid(transport.register(model_id, filename, data_version, docker_image), "upload_id")
        authority.record_remote_id(request_id, upload_id)
    except Exception:
        try:
            authority.mark_unknown(request_id)
        except Exception:
            # The claim remains reserved even when its state cannot be updated.
            pass
        detail = f"; returned upload ID {upload_id}" if upload_id is not None else ""
        raise RuntimeError("model upload requires reconciliation" + detail) from None
    return upload_id
