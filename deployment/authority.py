"""Linux のローカルソケットを使い、送信側から評価側の送信権を照会する。"""

import json
import math
import os
import socket
import struct

from registry.store import _json


_LIMIT = 64 * 1024
_PEER_ID = struct.Struct("iII")


def _message_bytes(value):
    if not isinstance(value, dict):
        raise ValueError("upload authority requires a JSON object")
    content = (_json(value) + "\n").encode("utf-8")
    if len(content) > _LIMIT:
        raise ValueError("upload authority message is too large")
    return content


def read_message(stream):
    raw = stream.readline(_LIMIT + 1)
    if not raw.endswith(b"\n") or len(raw) > _LIMIT:
        raise ValueError("invalid upload authority message size or delimiter")
    message = json.loads(raw)
    if _message_bytes(message) != raw:
        raise ValueError("upload authority message is not canonical")
    return message


def write_message(stream, value):
    stream.write(_message_bytes(value))
    stream.flush()


def peer_uid(connection):
    if not hasattr(socket, "SO_PEERCRED"):
        raise RuntimeError("Linux peer credentials are required for upload authority")
    _, uid, _ = _PEER_ID.unpack(connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, _PEER_ID.size))
    return uid


class UploadAuthorityClient:
    """保護ラベルや台帳を開かず、許可された三つの操作だけを呼び出す。"""

    def __init__(self, socket_path, expected_evaluator_uid, *, timeout=180):
        if type(expected_evaluator_uid) is not int or not 0 < expected_evaluator_uid < 2**32 - 1:
            raise ValueError("upload authority requires the evaluator's non-root UID")
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("upload authority timeout must be positive and finite")
        self.socket_path = os.fspath(socket_path)
        self.expected_evaluator_uid = expected_evaluator_uid
        self.timeout = timeout

    def _call(self, operation, request_id, result_type, **details):
        request = {"version": 1, "request_id": request_id, "operation": operation, **details}
        try:
            if not hasattr(socket, "SO_PEERCRED"):
                raise RuntimeError("Linux peer credentials are required for upload authority")
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
                connection.settimeout(self.timeout)
                connection.connect(self.socket_path)
                if peer_uid(connection) != self.expected_evaluator_uid:
                    raise ValueError("upload authority peer differs from the expected evaluator")
                with connection.makefile("rwb") as stream:
                    write_message(stream, request)
                    reply = read_message(stream)
            if (set(reply) != {"version", "result"} or type(reply["version"]) is not int or reply["version"] != 1
                    or type(reply["result"]) is not result_type):
                raise ValueError("upload authority did not confirm the operation")
        except (OSError, ValueError, TypeError, RecursionError, RuntimeError):
            raise RuntimeError("upload authority unavailable") from None
        return reply["result"]

    def claim_upload(self, statement, request_spec):
        return self._call("claim", statement["request_id"], bool, statement=statement, spec=request_spec)

    def record_remote_id(self, request_id, remote_id):
        self._call("track", request_id, type(None), remote_id=remote_id)

    def mark_unknown(self, request_id):
        self._call("unknown", request_id, type(None))
