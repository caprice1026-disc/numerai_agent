"""署名と送信権を照合し、モデルの登録を一度だけ試みる。"""

import hashlib
import json
from pathlib import Path
from uuid import UUID

from deployment.handoff import verify_handoff
from registry.store import _json


class ModelUploadReconciliationRequired(RuntimeError):
    """送信結果が未確定で、台帳の照合が必要になった。"""

    def __init__(self, upload_id):
        self.upload_id = upload_id
        detail = f"; returned upload ID {upload_id}" if upload_id is not None else ""
        super().__init__("model upload requires reconciliation" + detail)


def canonical_uuid(value, field):
    try:
        if isinstance(value, str) and str(UUID(value)) == value:
            return value
    except ValueError:
        pass
    raise ValueError(f"{field} must be a canonical UUID")


def verify_model_upload(payload, signature, public_key, package_path, request_spec, *, request_id, model_id, round_number):
    """別に指定した提出先と署名済みの設定・パッケージをローカルで照合する。"""
    statement = verify_handoff(payload, public_key, signature, package_path, request_id=request_id,
                               model_id=model_id, round_number=round_number)
    if not isinstance(request_spec, dict) or request_spec.get("remote_kind") != "upload":
        raise ValueError("model upload requires a registered upload spec")
    encoded_spec = _json(request_spec).encode("utf-8")
    if hashlib.sha256(encoded_spec).hexdigest() != statement["spec_sha256"]:
        raise ValueError("model upload spec differs from the signed handoff")
    request_spec = json.loads(encoded_spec)
    canonical_uuid(model_id, "model_id")
    for key in ("round_id", "data_version_id", "docker_image_id"):
        canonical_uuid(request_spec.get(key), key)
    return statement, request_spec


def _send_verified_model_upload(authority, transport, statement, request_spec, package_path):
    request_id = statement["request_id"]
    model_id = statement["model_id"]
    round_number = statement["round_number"]
    round_id = request_spec["round_id"]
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
        result = transport.register(model_id, filename, request_spec["data_version_id"], request_spec["docker_image_id"])
        upload_id = canonical_uuid(result, "upload_id")
        authority.record_remote_id(request_id, upload_id)
    except Exception:
        try:
            authority.mark_unknown(request_id)
        except Exception:
            # The claim remains reserved even when its state cannot be updated.
            pass
        raise ModelUploadReconciliationRequired(upload_id) from None
    return upload_id


def send_model_upload(authority, transport, payload, signature, public_key, package_path, request_spec, *,
                      request_id, model_id, round_number):
    """送信権の台帳と通信先を分け、登録IDだけを追跡開始として保存する。"""
    statement, spec = verify_model_upload(payload, signature, public_key, package_path, request_spec, request_id=request_id,
                                         model_id=model_id, round_number=round_number)
    return _send_verified_model_upload(authority, transport, statement, spec, package_path)
