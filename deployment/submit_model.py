"""提出側で署名済みのモデルと送信設定を照合し、明示した場合だけ送信する。"""

import argparse
import json
import os
from pathlib import Path
import sys

from deployment.authority import UploadAuthorityClient
from deployment.model_upload import ModelUploadReconciliationRequired, _send_verified_model_upload, verify_model_upload
from deployment.upload_transport import NumeraiUploadTransport
from registry.store import _json


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    bundle = argparse.ArgumentParser(add_help=False)
    bundle.add_argument("handoff", type=Path)
    bundle.add_argument("signature", type=Path)
    bundle.add_argument("evaluator_public_key", type=Path)
    bundle.add_argument("package", type=Path)
    bundle.add_argument("spec", type=Path)
    bundle.add_argument("request_id")
    bundle.add_argument("model_id")
    bundle.add_argument("round_number", type=int)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("verify", parents=[bundle], help="verify signed files locally")
    send = actions.add_parser("send", parents=[bundle], help="request authority and send the model")
    send.add_argument("--authority-socket", required=True, type=Path)
    send.add_argument("--evaluator-uid", required=True, type=int)
    args = parser.parse_args(argv)
    try:
        key = args.evaluator_public_key.read_text(encoding="utf-8").strip()
        if len(key.splitlines()) != 1:
            raise ValueError("expected one evaluator public key")
        statement, spec = verify_model_upload(
            args.handoff.read_bytes(), args.signature.read_text(encoding="ascii"), " ".join(key.split()[:2]),
            args.package, json.loads(args.spec.read_bytes()), request_id=args.request_id, model_id=args.model_id,
            round_number=args.round_number,
        )
        identity = {name: statement[name] for name in ("request_id", "model_id", "round_number", "package_sha256")}
        if args.action == "verify":
            print(_json({"status": "verified", **identity}))
            return 0
        if sys.platform != "linux":
            raise RuntimeError("model upload authority requires Linux")
        authority = UploadAuthorityClient(args.authority_socket, args.evaluator_uid)
        transport = NumeraiUploadTransport(None, os.getenv("NUMERAI_PUBLIC_ID"), os.getenv("NUMERAI_SECRET_KEY"))
        upload_id = _send_verified_model_upload(authority, transport, statement, spec, args.package)
    except ModelUploadReconciliationRequired as error:
        receipt = {"status": "reconciliation_required", **identity}
        if error.upload_id is not None:
            receipt["upload_id"] = error.upload_id
        print(_json(receipt))
        return 1
    except Exception:
        print("model upload unavailable", file=sys.stderr)
        return 1
    if upload_id is None:
        print(_json({"status": "not_claimed", **identity}))
        return 1
    print(_json({"status": "tracking", "upload_id": upload_id, **identity}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
