import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from deployment.handoff import NAMESPACE, handoff_payload, verify_handoff


DESTINATION = {"request_id": "fixture-request", "model_id": "fixture-model", "round_number": 1413}
PACKAGE = b"synthetic submission package"


def _statement():
    return {"version": 1, "scope": "deployment_preparation", **DESTINATION, "candidate_id": "a" * 64,
            "holdout_query_id": "fixture-holdout", "package_sha256": hashlib.sha256(PACKAGE).hexdigest(),
            "spec_sha256": "b" * 64, "holdout_receipt_sha256": "c" * 64, "scoring_proof_sha256": "d" * 64}


class DeploymentHandoffPayloadTests(unittest.TestCase):
    def test_payload_is_canonical_and_accepts_only_the_fixed_statement_fields(self):
        statement = _statement()
        expected = (json.dumps(statement, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
        self.assertEqual(handoff_payload(statement), expected)
        invalid = ({"label": 1}, {"version": True}, {"scope": "deployment"}, {"round_number": 1413.0},
                   {"model_id": " "}, {"holdout_query_id": 1}, {"candidate_id": "A" * 64}, {"spec_sha256": "short"})
        for fields in invalid:
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                handoff_payload(dict(statement, **fields))


@unittest.skipUnless(shutil.which("ssh-keygen"), "local OpenSSH is needed for the signed handoff")
class DeploymentHandoffVerificationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.package = self.root / "package"
        self.package.write_bytes(PACKAGE)
        self.key = self._make_key("trusted-evaluator")
        self.public_key = self._public_key(self.key)
        self.statement = _statement()
        self.payload = handoff_payload(self.statement)

    def _make_key(self, name):
        key = self.root / name
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=10)
        return key

    def _public_key(self, key):
        return " ".join(key.with_suffix(".pub").read_text(encoding="ascii").split()[:2])

    def _sign(self, payload, *, namespace=NAMESPACE):
        signed = subprocess.run(["ssh-keygen", "-Y", "sign", "-f", str(self.key), "-n", namespace],
                                input=payload, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=10)
        return signed.stdout.decode("ascii")

    def test_verifies_package_and_independent_destination(self):
        signature = self._sign(self.payload)
        self.assertEqual(verify_handoff(self.payload, self.public_key, signature, self.package, **DESTINATION), self.statement)
        for field, value in (("request_id", "other-request"), ("model_id", "other-model"), ("round_number", 1414)):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, field):
                verify_handoff(self.payload, self.public_key, signature, self.package, **dict(DESTINATION, **{field: value}))
        self.package.write_bytes(PACKAGE + b"changed")
        with self.assertRaisesRegex(ValueError, "package SHA-256 differs"):
            verify_handoff(self.payload, self.public_key, signature, self.package, **DESTINATION)

    def test_rejects_a_signed_noncanonical_payload(self):
        noncanonical = json.dumps(self.statement, indent=2).encode("utf-8")
        with self.assertRaisesRegex(ValueError, "not canonical"):
            verify_handoff(noncanonical, self.public_key, self._sign(noncanonical), self.package, **DESTINATION)

    def test_rejects_a_different_key_or_signature_namespace(self):
        other_key = self._public_key(self._make_key("other-evaluator"))
        with self.assertRaisesRegex(ValueError, "signature could not be verified"):
            verify_handoff(self.payload, other_key, self._sign(self.payload), self.package, **DESTINATION)
        signature = self._sign(self.payload, namespace="another-workflow")
        with self.assertRaisesRegex(ValueError, "signature could not be verified"):
            verify_handoff(self.payload, self.public_key, signature, self.package, **DESTINATION)

    def test_cli_accepts_a_trusted_openssh_public_key_file(self):
        payload = self.root / "handoff.json"
        signature = payload.with_suffix(".sig")
        payload.write_bytes(self.payload)
        signature.write_bytes(self._sign(self.payload).encode("ascii"))
        result = subprocess.run([sys.executable, "-B", "-m", "deployment.handoff", str(payload), str(signature),
                                 str(self.key.with_suffix(".pub")), str(self.package), DESTINATION["request_id"],
                                 DESTINATION["model_id"], str(DESTINATION["round_number"])],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, timeout=10)
        self.assertEqual(json.loads(result.stdout), self.statement)
