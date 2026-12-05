"""評価台帳の送信権と送信結果を、指定UIDからのUnixソケット接続で処理する。"""

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import signal
import socket
import socketserver
import sqlite3
import stat
import sys

from deployment.authority import peer_uid, read_message, write_message
from deployment.model_upload import canonical_uuid
from evaluation.deployment_claim import claim_upload
from registry.store import _identifier


_ENVELOPE = {"version", "operation", "request_id"}
_FIELDS = {"claim": {"statement", "spec"}, "track": {"remote_id"}, "unknown": set()}
_ERROR = {"version": 1, "error": "authority unavailable"}


def _apply(ledger, request_id, message):
    if (not isinstance(message, dict) or type(message.get("version")) is not int
            or message["version"] != 1 or message.get("request_id") != request_id):
        raise ValueError("invalid authority request")
    operation = message.get("operation")
    if (not isinstance(operation, str) or operation not in _FIELDS
            or message.keys() != (_ENVELOPE | _FIELDS[operation])):
        raise ValueError("invalid authority operation")
    if operation == "claim":
        statement, spec = message["statement"], message["spec"]
        if not isinstance(statement, dict) or statement.get("request_id") != request_id or not isinstance(spec, dict):
            raise ValueError("invalid authority claim")
        result = claim_upload(ledger, statement, spec)
        if type(result) is not bool:
            raise RuntimeError("invalid authority claim result")
        return result
    if operation == "track":
        ledger.record_remote_id(request_id, canonical_uuid(message["remote_id"], "remote_id"))
    else:
        ledger.mark_unknown(request_id)
    return None


class _Handler(socketserver.StreamRequestHandler):
    timeout = 10

    def handle(self):
        try:
            message = read_message(self.rfile)
            result = _apply(self.server.ledger, self.server.request_id, message)
            response = {"version": 1, "result": result}
        except Exception:
            response = _ERROR
        write_message(self.wfile, response)


class _Server(socketserver.TCPServer):
    address_family = getattr(socket, "AF_UNIX", None)

    def __init__(self, ledger, socket_path, request_id, allowed_sender_uid):
        self.ledger = ledger
        self.request_id = request_id
        self.allowed_sender_uid = allowed_sender_uid
        super().__init__(str(socket_path), _Handler, bind_and_activate=False)

    def verify_request(self, request, client_address):
        try:
            return peer_uid(request) == self.allowed_sender_uid
        except Exception:
            return False

    def handle_error(self, request, client_address):
        # Errors from a closed connection must not expose the protected context.
        pass


def _evaluator_uid(allowed_sender_uid):
    if sys.platform != "linux" or _Server.address_family is None:
        raise RuntimeError("upload authority requires Linux")
    evaluator_uid = os.geteuid()
    if evaluator_uid == 0:
        raise ValueError("evaluator UID must be non-root")
    if (type(allowed_sender_uid) is not int or not 0 < allowed_sender_uid < 2**32 - 1
            or allowed_sender_uid == evaluator_uid):
        raise ValueError("sender UID must be non-root and distinct from evaluator UID")
    return evaluator_uid


def serve_upload_authority(ledger, socket_path, request_id, allowed_sender_uid):
    """指定した送信要求を処理し、終了時に自分がbindしたソケットを削除する。"""
    evaluator_uid = _evaluator_uid(allowed_sender_uid)
    _identifier(request_id, "request_id")
    endpoint = Path(socket_path)
    if not endpoint.name:
        raise ValueError("socket path must name an endpoint")
    parent = endpoint.parent.resolve(strict=True)
    parent_stat = parent.stat()
    if (not stat.S_ISDIR(parent_stat.st_mode) or parent_stat.st_uid not in (0, evaluator_uid)
            or parent_stat.st_mode & (stat.S_IWGRP | stat.S_IWOTH)):
        raise ValueError("socket directory must be controlled by the evaluator")
    endpoint = parent / endpoint.name
    bound = None
    try:
        with _Server(ledger, endpoint, request_id, allowed_sender_uid) as server:
            server.server_bind()
            bound = endpoint.lstat()
            if not stat.S_ISSOCK(bound.st_mode):
                raise RuntimeError("bound socket path was replaced")
            endpoint.chmod(0o660)
            server.server_activate()
            server.serve_forever()
    finally:
        if bound is not None and stat.S_ISSOCK(bound.st_mode):
            try:
                current = endpoint.lstat()
                if stat.S_ISSOCK(current.st_mode) and os.path.samestat(bound, current):
                    endpoint.unlink()
            except FileNotFoundError:
                pass


def _terminate(signum, frame):
    raise KeyboardInterrupt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("registry", type=Path)
    parser.add_argument("request_id")
    parser.add_argument("socket_path", type=Path)
    parser.add_argument("allowed_sender_uid", type=int)
    parser.add_argument("reviewer_public_key", type=Path)
    parser.add_argument("review_evidence", type=Path)
    parser.add_argument("review_signature", type=Path)
    args = parser.parse_args()
    try:
        _evaluator_uid(args.allowed_sender_uid)
        from deployment.provenance import VerifiedDeploymentLedger
        from registry.store import Registry

        public_key = args.reviewer_public_key.read_text(encoding="utf-8").strip()
        if len(public_key.splitlines()) != 1 or len(public_key.split()) < 2:
            raise ValueError("invalid reviewer public key")
        evidence = json.loads(args.review_evidence.read_bytes())
        signature = args.review_signature.read_text(encoding="ascii")
        database = args.registry.resolve(strict=True).as_uri() + "?mode=rw"
        signal.signal(signal.SIGTERM, _terminate)
        with closing(sqlite3.connect(database, uri=True, timeout=30, isolation_level=None)) as connection:
            connection.execute("PRAGMA foreign_keys = ON")
            registry = Registry.__new__(Registry)
            registry.connection = connection
            ledger = VerifiedDeploymentLedger(registry, review_public_key=" ".join(public_key.split()[:2]),
                                              review_evidence=evidence, review_signature=signature)
            if ledger.get_request(args.request_id)["spec"].get("remote_kind") != "upload":
                raise ValueError("request is not a model upload")
            serve_upload_authority(ledger, args.socket_path, args.request_id, args.allowed_sender_uid)
    except KeyboardInterrupt:
        pass
    except Exception:
        parser.exit(1, "upload authority unavailable\n")


if __name__ == "__main__":
    main()
