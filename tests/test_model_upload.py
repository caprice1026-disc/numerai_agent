from contextlib import closing, redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from deployment import submit_model
from deployment.handoff import NAMESPACE, handoff_payload
from deployment.ledger import DeploymentLedger
from deployment.model_upload import send_model_upload
from deployment.reconciliation import reconcile
from deployment.upload_transport import NumeraiUploadTransport, UploadTransportError
from evaluation.deployment_claim import claim_upload
from registry.store import Registry, _json


REQUEST_ID = "fixture-request"
MODEL_ID = "aaaaaa01-aaaa-4aaa-aaaa-aaaaaaaaaaaa"
ROUND_NUMBER = 1413
UPLOAD_ID = "aaaaaa02-aaaa-4aaa-aaaa-aaaaaaaaaaaa"
SPEC = {"remote_kind": "upload", "round_id": "aaaaaa03-aaaa-4aaa-aaaa-aaaaaaaaaaaa",
        "data_version_id": "aaaaaa04-aaaa-4aaa-aaaa-aaaaaaaaaaaa",
        "docker_image_id": "aaaaaa05-aaaa-4aaa-aaaa-aaaaaaaaaaaa", "expected_tickers": 3}
PACKAGE = b"synthetic submission package"
PACKAGE_SHA = hashlib.sha256(PACKAGE).hexdigest()
SERVER_FILENAME = "fixture/model.pkl"
STORAGE_URL = "fixture-storage-url"
CREDENTIAL_ENV = {"NUMERAI_PUBLIC_ID", "NUMERAI_SECRET_KEY", "NUMERAI_MCP_AUTH"}


def credential_free_environment():
    return {name: os.environ[name] for name in os.environ if name not in CREDENTIAL_ENV}


class SyntheticAuthority(DeploymentLedger):
    """Use the real local attempt transitions with a synthetic evaluation stub."""

    def __init__(self, registry, calls):
        super().__init__(registry)
        self.calls = calls

    def _check_holdout(self, candidate_id, query_id):
        pass

    def _check_package(self, candidate_id, package_sha256):
        pass

    def claim_upload(self, statement, request_spec):
        self.calls.append(("claim", statement, request_spec))
        return claim_upload(self, statement, request_spec)

    def record_remote_id(self, request_id, remote_id):
        self.calls.append(("track", request_id, remote_id))
        super().record_remote_id(request_id, remote_id)

    def mark_unknown(self, request_id):
        self.calls.append(("unknown", request_id))
        super().mark_unknown(request_id)


class FixtureTransport:
    def __init__(self, calls, *, closed_on=None, put_fails=False, lost_registration=False, upload_id=UPLOAD_ID):
        self.calls = calls
        self.round_reads = 0
        self.closed_on = closed_on
        self.put_fails = put_fails
        self.lost_registration = lost_registration
        self.upload_id = upload_id
        self.committed = []

    def check_round(self, round_number, round_id):
        self.calls.append(("round", round_number, round_id))
        self.round_reads += 1
        if self.round_reads == self.closed_on:
            raise RuntimeError("synthetic round closed")

    def authorize(self, model_id, filename):
        self.calls.append(("authorize", model_id, filename))
        return SERVER_FILENAME, STORAGE_URL

    def put(self, url, data):
        self.calls.append(("put", url, data))
        if self.put_fails:
            raise RuntimeError("synthetic PUT response included sensitive details")

    def register(self, model_id, filename, data_version_id, docker_image_id):
        self.calls.append(("register", model_id, filename, data_version_id, docker_image_id))
        self.committed.append(self.upload_id)
        if self.lost_registration:
            raise TimeoutError("synthetic response lost after commit")
        return self.upload_id


@unittest.skipUnless(shutil.which("ssh-keygen"), "local OpenSSH is needed for a real synthetic handoff signature")
class ModelUploadTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.database = root / "registry.sqlite"
        self.package = root / "private-local-name.pkl"
        self.package.write_bytes(PACKAGE)
        self.calls = []
        self.registry = Registry(self.database)
        self.addCleanup(self.registry.close)
        self.authority = SyntheticAuthority(self.registry, self.calls)
        evaluator = root / "fixture-evaluator"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(evaluator)], check=True, timeout=10,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.public_key = " ".join(evaluator.with_suffix(".pub").read_text(encoding="ascii").split()[:2])
        self.key = evaluator
        self.statement = {"version": 1, "scope": "deployment_preparation", "request_id": REQUEST_ID, "model_id": MODEL_ID,
                          "round_number": ROUND_NUMBER, "candidate_id": "b" * 64, "holdout_query_id": "synthetic-query",
                          "package_sha256": PACKAGE_SHA, "spec_sha256": hashlib.sha256(_json(SPEC).encode()).hexdigest(),
                          "holdout_receipt_sha256": "c" * 64, "scoring_proof_sha256": "d" * 64}
        self.payload, self.signature = self.sign_handoff(self.statement)
        self.authority.prepare(REQUEST_ID, MODEL_ID, ROUND_NUMBER, self.statement["candidate_id"],
                               self.statement["holdout_query_id"], PACKAGE_SHA, SPEC)
        self.registry.connection.executescript("""
            CREATE TABLE holdout_queries (query_id TEXT PRIMARY KEY, receipt_sha256 TEXT NOT NULL);
            CREATE TABLE holdout_scoring_proofs (query_id TEXT PRIMARY KEY, sha256 TEXT NOT NULL);
        """)
        self.registry.connection.execute("INSERT INTO holdout_queries VALUES (?, ?)",
                                         (self.statement["holdout_query_id"], self.statement["holdout_receipt_sha256"]))
        self.registry.connection.execute("INSERT INTO holdout_scoring_proofs VALUES (?, ?)",
                                         (self.statement["holdout_query_id"], self.statement["scoring_proof_sha256"]))

    def sign_handoff(self, statement):
        payload = handoff_payload(statement)
        signed = subprocess.run(["ssh-keygen", "-Y", "sign", "-f", str(self.key), "-n", NAMESPACE],
                                input=payload, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=10)
        return payload, signed.stdout.decode("ascii")

    def send(self, transport, *, authority=None, spec=SPEC, model_id=MODEL_ID, signed=None):
        payload, signature = (self.payload, self.signature) if signed is None else signed
        return send_model_upload(self.authority if authority is None else authority, transport, payload, signature,
                                 self.public_key, self.package, spec, request_id=REQUEST_ID, model_id=model_id,
                                 round_number=ROUND_NUMBER)

    def assert_state(self, state, remote_id=None):
        request = self.authority.get_request(REQUEST_ID)
        self.assertEqual((request["state"], request["remote_id"]), (state, remote_id))
        self.assertEqual(self.authority.observations(REQUEST_ID), [])

    def submit_arguments(self, action, *, spec=SPEC, signature=None):
        root = self.package.parent
        payload, signed, key, spec_file = (root / name for name in ("handoff.json", "handoff.sig", "evaluator.pub", "spec.json"))
        payload.write_bytes(self.payload)
        signed.write_text(self.signature if signature is None else signature, encoding="ascii")
        key.write_text(self.public_key + "\n", encoding="ascii")
        spec_file.write_text(_json(spec), encoding="utf-8")
        arguments = [action, *(str(path) for path in (payload, signed, key, self.package, spec_file)),
                     REQUEST_ID, MODEL_ID, str(ROUND_NUMBER)]
        if action == "send":
            arguments += ["--authority-socket", str(root / "unused.sock"), "--evaluator-uid", "10001"]
        return arguments

    def test_verify_cli_works_without_credentials_or_authority_socket(self):
        result = subprocess.run([sys.executable, "-B", "-m", "deployment.submit_model", *self.submit_arguments("verify")],
                                env=credential_free_environment(), capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual(json.loads(result.stdout), {"status": "verified", "request_id": REQUEST_ID, "model_id": MODEL_ID,
                                                      "round_number": ROUND_NUMBER, "package_sha256": PACKAGE_SHA})
        self.assert_state("prepared")

    def test_invalid_cli_send_does_not_read_secrets_or_construct_authority(self):
        reads = []

        class ObservedEnvironment(dict):
            def __getitem__(self, name):
                if name in CREDENTIAL_ENV:
                    reads.append(name)
                return super().__getitem__(name)

            def get(self, name, default=None):
                if name in CREDENTIAL_ENV:
                    reads.append(name)
                return super().get(name, default)

        for invalid in ({"spec": {**SPEC, "expected_tickers": 4}}, {"signature": "invalid synthetic signature"}):
            arguments = self.submit_arguments("send", **invalid)
            stdout, stderr = io.StringIO(), io.StringIO()
            with (self.subTest(argument=next(iter(invalid))), patch.object(submit_model.sys, "platform", "linux"),
                  patch.object(submit_model.os, "environ", ObservedEnvironment(credential_free_environment())),
                  patch.object(submit_model, "UploadAuthorityClient") as authority,
                  patch.object(submit_model, "NumeraiUploadTransport") as transport,
                  redirect_stdout(stdout), redirect_stderr(stderr)):
                self.assertEqual(submit_model.main(arguments), 1)
                authority.assert_not_called()
                transport.assert_not_called()
                self.assertEqual(reads, [])
                self.assertEqual((stdout.getvalue(), stderr.getvalue()), ("", "model upload unavailable\n"))
        self.assert_state("prepared")

    def test_cli_exposes_known_upload_id_after_local_receipt_failure(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        arguments = self.submit_arguments("send")
        transport = FixtureTransport(self.calls)
        environment = {**credential_free_environment(), "NUMERAI_PUBLIC_ID": "fixture-public", "NUMERAI_SECRET_KEY": "fixture-secret"}
        with (patch.object(submit_model.sys, "platform", "linux"),
              patch.object(submit_model.os, "environ", environment),
              patch.object(submit_model, "UploadAuthorityClient", return_value=self.authority),
              patch.object(submit_model, "NumeraiUploadTransport", return_value=transport),
              patch.object(self.authority, "record_remote_id", side_effect=RuntimeError("unpublished local receipt error")),
              redirect_stdout(stdout), redirect_stderr(stderr)):
            self.assertEqual(submit_model.main(arguments), 1)
        self.assertEqual(json.loads(stdout.getvalue()), {"status": "reconciliation_required", "upload_id": UPLOAD_ID,
                                                         "request_id": REQUEST_ID, "model_id": MODEL_ID,
                                                         "round_number": ROUND_NUMBER, "package_sha256": PACKAGE_SHA})
        self.assertEqual(stderr.getvalue(), "")
        self.assertEqual(transport.committed, [UPLOAD_ID])
        self.assert_state("unknown")

    def test_success_tracks_upload_id_without_observing_a_submission(self):
        transport = FixtureTransport(self.calls)
        self.assertEqual(self.send(transport), UPLOAD_ID)
        round_check = ("round", ROUND_NUMBER, SPEC["round_id"])
        self.assertEqual(self.calls, [round_check, ("claim", self.statement, SPEC), ("authorize", MODEL_ID, PACKAGE_SHA + ".pkl"),
                                      ("put", STORAGE_URL, PACKAGE), round_check,
                                      ("register", MODEL_ID, SERVER_FILENAME, SPEC["data_version_id"], SPEC["docker_image_id"]),
                                      ("track", REQUEST_ID, UPLOAD_ID)])
        self.assert_state("tracking", UPLOAD_ID)
        self.assertIsNone(self.send(transport))
        self.assertEqual(transport.committed, [UPLOAD_ID])
        self.assertEqual(sum(call[0] == "put" for call in self.calls), 1)

    def test_timeout_after_provider_commit_keeps_unknown_across_reopen(self):
        transport = FixtureTransport(self.calls, lost_registration=True)
        with self.assertRaises(RuntimeError) as error:
            self.send(transport)
        self.assertNotIn("synthetic response lost", str(error.exception))
        self.assertEqual(transport.committed, [UPLOAD_ID])
        self.assert_state("unknown")
        with closing(Registry(self.database)) as reopened:
            self.assertIsNone(self.send(transport, authority=SyntheticAuthority(reopened, self.calls)))
        self.assert_state("unknown")
        self.assertEqual(transport.committed, [UPLOAD_ID])
        self.assertEqual(sum(call[0] == "put" for call in self.calls), 1)

    def test_failed_put_never_registers(self):
        transport = FixtureTransport(self.calls, put_fails=True)
        with self.assertRaises(RuntimeError) as error:
            self.send(transport)
        self.assertNotIn("sensitive details", str(error.exception))
        self.assertEqual([call[0] for call in self.calls], ["round", "claim", "authorize", "put", "unknown"])
        self.assert_state("unknown")

    def test_round_closed_after_put_never_registers(self):
        with self.assertRaises(RuntimeError):
            self.send(FixtureTransport(self.calls, closed_on=2))
        self.assertEqual([call[0] for call in self.calls], ["round", "claim", "authorize", "put", "round", "unknown"])
        self.assert_state("unknown")

    def test_changed_package_spec_or_destination_is_rejected_before_claim(self):
        transport = FixtureTransport(self.calls)
        for invalid in ({"spec": {**SPEC, "expected_tickers": 4}}, {"model_id": UPLOAD_ID}):
            with self.subTest(argument=next(iter(invalid))), self.assertRaises(ValueError):
                self.send(transport, **invalid)
        self.package.write_bytes(b"different local package")
        with self.assertRaises(ValueError):
            self.send(transport)
        self.assertEqual(self.calls, [])
        self.assert_state("prepared")

    def test_signed_spec_requires_fixed_uuids_and_upload_kind(self):
        transport = FixtureTransport(self.calls)
        for invalid in ({"remote_kind": "submission"}, {"round_id": None}, {"docker_image_id": SPEC["docker_image_id"].upper()},
                        {"data_version_id": "runtime-name"}):
            with self.subTest(field=next(iter(invalid))):
                spec = {**SPEC, **invalid}
                signed = self.sign_handoff({**self.statement, "spec_sha256": hashlib.sha256(_json(spec).encode()).hexdigest()})
                with self.assertRaises(ValueError):
                    self.send(transport, spec=spec, signed=signed)
        self.assertEqual(self.calls, [])
        self.assert_state("prepared")

    def test_invalid_remote_id_keeps_unknown(self):
        with self.assertRaises(RuntimeError):
            self.send(FixtureTransport(self.calls, upload_id=UPLOAD_ID.upper()))
        self.assertEqual([call[0] for call in self.calls][-2:], ["register", "unknown"])
        self.assert_state("unknown")

    def test_changed_evaluation_evidence_refuses_claim(self):
        self.registry.connection.execute("UPDATE holdout_scoring_proofs SET sha256=? WHERE query_id=?",
                                         ("e" * 64, self.statement["holdout_query_id"]))
        with self.assertRaisesRegex(ValueError, "current holdout evidence"):
            self.send(FixtureTransport(self.calls))
        self.assertEqual([call[0] for call in self.calls], ["round", "claim"])
        self.assert_state("prepared")

    def test_failed_local_receipt_write_reports_known_upload_id_without_resending(self):
        transport = FixtureTransport(self.calls)
        with patch.object(self.authority, "record_remote_id", side_effect=RuntimeError("synthetic local write failed")):
            with self.assertRaisesRegex(RuntimeError, UPLOAD_ID) as error:
                self.send(transport)
            self.assertNotIn("synthetic local write failed", str(error.exception))
        self.assert_state("unknown")
        self.assertIsNone(self.send(transport))
        self.assertEqual(transport.committed, [UPLOAD_ID])
        self.authority.record_remote_id(REQUEST_ID, UPLOAD_ID)
        api = Mock(spec_set=["raw_query"])
        api.raw_query.return_value = {"data": {"computePickles": [{"id": UPLOAD_ID, "modelId": MODEL_ID}],
                                              "submissions": []}}
        observed = reconcile(api, self.authority, REQUEST_ID, "recovered-upload")
        self.assertEqual(observed["upload"]["id"], UPLOAD_ID)
        self.assertEqual(observed["status"], "unverified_link")
        self.assertIsNone(observed["submission"])
        self.assertEqual(self.authority.get_request(REQUEST_ID)["state"], "tracking")
        api.raw_query.assert_called_once()
        self.assertTrue(api.raw_query.call_args.args[0].lstrip().startswith("query"))

    def test_sent_payload_is_the_verified_snapshot(self):
        transport = FixtureTransport(self.calls)
        original_authorize = transport.authorize

        def change_local_package(model_id, filename):
            self.package.write_bytes(b"changed after verification")
            return original_authorize(model_id, filename)

        with patch.object(transport, "authorize", side_effect=change_local_package):
            self.assertEqual(self.send(transport), UPLOAD_ID)
        self.assertIn(("put", STORAGE_URL, PACKAGE), self.calls)


class HttpResponse:
    def __init__(self, status_code, answer=None):
        self.status_code = status_code
        self.body = json.dumps(answer).encode("utf-8")
        self.closed = False

    def iter_content(self, chunk_size):
        if type(chunk_size) is not int or chunk_size <= 0:
            raise AssertionError("HTTP response must be read in bounded chunks")
        for index in range(0, len(self.body), chunk_size):
            yield self.body[index:index + chunk_size]

    def close(self):
        self.closed = True


class HttpSession:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.responses.pop(0)


class NumeraiUploadTransportTests(unittest.TestCase):
    def assert_bounded_http_call(self, options):
        self.assertIs(options["allow_redirects"], False)
        self.assertIs(options["stream"], True)
        timeout = options["timeout"]
        self.assertEqual(len(timeout), 2)
        self.assertTrue(all(value > 0 for value in timeout))

    def test_server_error_does_not_retry_registration(self):
        transport = NumeraiUploadTransport(None, "fixture-public", "fixture-secret")
        with patch("deployment.upload_transport.HTTPSConnection") as https:
            connection = https.return_value
            connection.getresponse.return_value.status = 503
            with self.assertRaises(UploadTransportError):
                transport.register(MODEL_ID, SERVER_FILENAME, SPEC["data_version_id"], SPEC["docker_image_id"])
        https.assert_called_once_with("api-tournament.numer.ai", timeout=10)
        connection.connect.assert_called_once_with()
        connection.sock.settimeout.assert_called_once_with(30)
        connection.request.assert_called_once()
        self.assertEqual(connection.request.call_args.args, ("POST", "/"))
        request = json.loads(connection.request.call_args.kwargs["body"])
        self.assertTrue(request["query"].lstrip().startswith("mutation"))
        self.assertEqual(request["variables"], {"filename": SERVER_FILENAME, "tournament": 8, "modelId": MODEL_ID,
                                                 "dataVersionId": SPEC["data_version_id"], "dockerImageId": SPEC["docker_image_id"]})
        connection.close.assert_called_once_with()

    def test_storage_failure_never_sends_api_credentials(self):
        url = "https://compute-pickles.s3.us-east-1.amazonaws.com/model.pkl?signature=fixture"
        authorization = HttpResponse(200, {"data": {"computePickleUploadAuth": {"filename": SERVER_FILENAME, "url": url}}})
        rejected = HttpResponse(403)
        session = HttpSession(authorization, rejected)
        transport = NumeraiUploadTransport(session, "fixture-public", "fixture-secret")
        self.assertEqual(transport.authorize(MODEL_ID, PACKAGE_SHA + ".pkl"), (SERVER_FILENAME, url))
        with self.assertRaises(UploadTransportError):
            transport.put(url, PACKAGE)
        auth_call, put_call = session.calls
        self.assertEqual(auth_call[:2], ("POST", "https://api-tournament.numer.ai"))
        self.assertEqual(auth_call[2]["headers"]["Authorization"], "Token fixture-public$fixture-secret")
        self.assertEqual(put_call[:2], ("PUT", url))
        self.assertEqual(put_call[2]["headers"], {})
        self.assertEqual(put_call[2]["data"], PACKAGE)
        self.assert_bounded_http_call(auth_call[2])
        self.assert_bounded_http_call(put_call[2])
        self.assertTrue(all(response.closed for response in (authorization, rejected)))
