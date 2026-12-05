"""独立評価者が署名した評価証明を検証する。"""

import base64
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from meta_research.shadow import _hash
from registry.store import _json


NAMESPACE = "numerai-agent-evaluation-attestation-v1"
PRINCIPAL = "numerai-independent-evaluator"
PROOF_FIELDS = {"scoring_sha256", "authoritative_usage_sha256", "execution_boundary_sha256", "independent_suite_sha256"}


def _validate_public_key(key):
    if not isinstance(key, str) or not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]{68}", key):
        raise ValueError("expected a canonical ssh-ed25519 evaluator public key")
    blob = base64.b64decode(key.split()[1], validate=True)
    if not blob.startswith(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20") or len(blob) != 51:
        raise ValueError("invalid ssh-ed25519 evaluator public key")


def validate_policy(policy, selection_size):
    if not isinstance(policy, dict) or set(policy) != {"public_key", "minimum_candidate_gain"}:
        raise ValueError("evaluation policy must fix the public key and minimum candidate gain")
    _validate_public_key(policy["public_key"])
    minimum = policy["minimum_candidate_gain"]
    if type(minimum) is not int or not 1 <= minimum <= selection_size:
        raise ValueError("minimum candidate gain must be feasible and positive")


def payload(study_id, stage, challenge, result_sha256, proof):
    if (not all(_hash(value) for value in (study_id, challenge, result_sha256)) or stage not in {"selection", "confirmation"}
            or not isinstance(proof, dict) or set(proof) != PROOF_FIELDS or not all(_hash(value) for value in proof.values())):
        raise ValueError("attestation requires a fixed stage and four evidence digests")
    return (_json({"version": 1, "study_id": study_id, "stage": stage, "challenge": challenge,
                   "result_sha256": result_sha256, "proof": proof}) + "\n").encode("utf-8")


def verify(public_key, message, signature):
    _validate_public_key(public_key)
    if (not isinstance(signature, str) or len(signature) > 4096 or not signature.isascii()
            or not signature.startswith("-----BEGIN SSH SIGNATURE-----\n")
            or not signature.endswith("\n-----END SSH SIGNATURE-----")):
        raise ValueError("invalid evaluator signature encoding")
    if os.name == "nt":
        executable = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "OpenSSH" / "ssh-keygen.exe"
    else:
        match = shutil.which("ssh-keygen")
        if match is None:
            raise RuntimeError("OpenSSH evaluator verification is unavailable")
        executable = Path(match).resolve()
    if not executable.is_file():
        raise RuntimeError("OpenSSH evaluator verification is unavailable")
    with tempfile.TemporaryDirectory() as directory:
        signers = Path(directory) / "allowed_signers"
        signers.write_bytes(f'{PRINCIPAL} namespaces="{NAMESPACE}" {public_key}\n'.encode("ascii"))
        signature_file = Path(directory) / "proof.sig"
        signature_file.write_bytes((signature + "\n").encode("ascii"))
        result = subprocess.run([str(executable), "-Y", "verify", "-f", str(signers), "-I", PRINCIPAL,
                                 "-n", NAMESPACE, "-s", str(signature_file)], input=message,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
    if result.returncode != 0:
        raise ValueError("evaluator signature could not be verified with the registered key")
