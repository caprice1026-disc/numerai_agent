"""One-shot Numerai Classic model upload transport."""

from contextlib import contextmanager
from datetime import datetime, timezone
from http.client import HTTPSConnection
import json
import re
from urllib.parse import urlsplit

from deployment.model_upload import canonical_uuid


_API = "https://api-tournament.numer.ai"
_TOURNAMENT = 8
_GRAPHQL_TIMEOUT = (10, 30)
_STORAGE_TIMEOUT = (10, 120)
_RESPONSE_LIMIT = 64 * 1024
_S3_ENDPOINT = re.compile(
    r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*"
    r"s3(?:[.-](?:dualstack\.)?[a-z]{2}(?:-[a-z]+)+-\d+)?\.amazonaws\.com"
)
_FILE_PART = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*")

_ROUND = """
query($tournament: Int!) {
  rounds(tournament: $tournament, number: 0) {
    id number tournament openTime closeTime resolvedGeneral
  }
}
"""
_AUTHORIZE = """
query($filename: String!, $modelId: String) {
  computePickleUploadAuth(filename: $filename, modelId: $modelId) { filename url }
}
"""
_REGISTER = """
mutation($filename: String!, $tournament: Int!, $modelId: String,
         $dataVersionId: String, $dockerImageId: String) {
  createComputePickleUpload(filename: $filename, tournament: $tournament, modelId: $modelId,
                            dataVersionId: $dataVersionId, dockerImageId: $dockerImageId) { id }
}
"""


class UploadTransportError(RuntimeError):
    """The upload transport could not verify a provider result."""


def _filename(value):
    return (isinstance(value, str) and 0 < len(value) <= 1024
            and all(_FILE_PART.fullmatch(part) for part in value.split("/")))


def _check_storage_url(value):
    if (not isinstance(value, str) or not 0 < len(value) <= 8192 or not value.isascii()
            or any(not 33 <= ord(char) <= 126 for char in value) or "\\" in value or "#" in value):
        raise UploadTransportError("Numerai returned an invalid storage URL")
    try:
        parts = urlsplit(value)
    except ValueError:
        raise UploadTransportError("Numerai returned an invalid storage URL") from None
    if (parts.scheme != "https" or not _S3_ENDPOINT.fullmatch(parts.netloc)
            or not parts.path or parts.path == "/" or not parts.query):
        raise UploadTransportError("Numerai returned an invalid storage URL")


def _round_time(value):
    if isinstance(value, str) and "T" in value:
        try:
            parsed = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
            if parsed.utcoffset() is not None:
                return parsed
        except ValueError:
            pass
    raise UploadTransportError("Numerai returned an invalid round timestamp")


def _read_stream(response):
    body = bytearray()
    for chunk in response.iter_content(chunk_size=8192):
        body.extend(chunk[:_RESPONSE_LIMIT + 1 - len(body)])
        if len(body) > _RESPONSE_LIMIT:
            break
    return body


class NumeraiUploadTransport:
    """Use direct HTTPS when session is None.

    Tests may supply a trusted requests-like session whose request() performs
    one attempt, honors the timeout and redirect options, and keeps URLs private.
    """

    def __init__(self, session, public_id, secret_key):
        if session is not None and not callable(getattr(session, "request", None)):
            raise ValueError("use the direct transport or inject a one-shot request implementation")
        if not all(isinstance(value, str) and 0 < len(value) <= 2048
                   and all(33 <= ord(char) <= 126 and char != "$" for char in value)
                   for value in (public_id, secret_key)):
            raise ValueError("invalid Numerai credentials")
        self._session = session
        self._authorization = f"Token {public_id}${secret_key}"

    @contextmanager
    def _response(self, method, url, headers, timeout, *, query=None, package=None):
        try:
            if self._session is not None:
                payload = {"json": query} if query is not None else {"data": package}
                response = self._session.request(method, url, headers=headers, timeout=timeout,
                                                 allow_redirects=False, stream=True, **payload)
                try:
                    yield response.status_code, lambda: _read_stream(response)
                finally:
                    response.close()
            else:
                parts = urlsplit(url)
                target = parts.path or "/"
                if parts.query:
                    target += "?" + parts.query
                body = json.dumps(query).encode("utf-8") if query is not None else package
                connection = HTTPSConnection(parts.netloc, timeout=timeout[0])
                try:
                    connection.connect()
                    connection.sock.settimeout(timeout[1])
                    connection.request(method, target, body=body, headers=headers)
                    response = connection.getresponse()
                    yield response.status, lambda: response.read(_RESPONSE_LIMIT + 1)
                finally:
                    connection.close()
        except UploadTransportError:
            raise
        except Exception:
            pass
        else:
            return
        raise UploadTransportError("Numerai upload transport request failed")

    def _graphql(self, query, variables, field, *, authorized):
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if authorized:
            headers["Authorization"] = self._authorization
        with self._response("POST", _API, headers, _GRAPHQL_TIMEOUT,
                            query={"query": query, "variables": variables}) as (status, read):
            if type(status) is not int or not 200 <= status < 300:
                raise UploadTransportError("Numerai GraphQL request failed")
            body = read()
        if len(body) > _RESPONSE_LIMIT:
            raise UploadTransportError("Numerai GraphQL response is too large")
        try:
            result = json.loads(body)
        except (ValueError, RecursionError):
            result = None
        if not isinstance(result, dict):
            raise UploadTransportError("Numerai returned invalid GraphQL data")
        data = result.get("data") if not result.get("errors") else None
        if not isinstance(data, dict) or field not in data:
            raise UploadTransportError("Numerai returned incomplete GraphQL data")
        return data[field]

    def check_round(self, round_number, round_id):
        if type(round_number) is not int or round_number <= 0:
            raise ValueError("round_number must be a positive integer")
        canonical_uuid(round_id, "round_id")
        rows = self._graphql(_ROUND, {"tournament": _TOURNAMENT}, "rounds", authorized=False)
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            raise UploadTransportError("Numerai did not return one current round")
        row = rows[0]
        if (row.get("id") != round_id or type(row.get("number")) is not int or row["number"] != round_number
                or type(row.get("tournament")) is not int or row["tournament"] != _TOURNAMENT
                or row.get("resolvedGeneral") is not False
                or not _round_time(row.get("openTime")) <= datetime.now(timezone.utc) < _round_time(row.get("closeTime"))):
            raise UploadTransportError("requested Numerai round is not open and current")

    def authorize(self, model_id, filename):
        canonical_uuid(model_id, "model_id")
        if not _filename(filename) or "/" in filename or not filename.endswith(".pkl"):
            raise ValueError("filename must be a pickle basename")
        result = self._graphql(_AUTHORIZE, {"filename": filename, "modelId": model_id},
                               "computePickleUploadAuth", authorized=True)
        if not isinstance(result, dict) or not _filename(result.get("filename")):
            raise UploadTransportError("Numerai returned an invalid upload filename")
        _check_storage_url(result.get("url"))
        return result["filename"], result["url"]

    def put(self, upload_url, package):
        _check_storage_url(upload_url)
        if type(package) is not bytes or not package:
            raise ValueError("package must be nonempty bytes")
        with self._response("PUT", upload_url, {}, _STORAGE_TIMEOUT, package=package) as (status, _):
            if type(status) is not int or not 200 <= status < 300:
                raise UploadTransportError("Numerai package upload failed")

    def register(self, model_id, server_filename, data_version_id, docker_image_id):
        if not _filename(server_filename):
            raise ValueError("invalid upload filename")
        variables = {"filename": server_filename, "tournament": _TOURNAMENT,
                     "modelId": canonical_uuid(model_id, "model_id"),
                     "dataVersionId": canonical_uuid(data_version_id, "data_version_id"),
                     "dockerImageId": canonical_uuid(docker_image_id, "docker_image_id")}
        result = self._graphql(_REGISTER, variables, "createComputePickleUpload", authorized=True)
        try:
            return canonical_uuid(result.get("id") if isinstance(result, dict) else None, "upload_id")
        except ValueError:
            raise UploadTransportError("Numerai returned an invalid upload ID") from None
