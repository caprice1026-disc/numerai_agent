"""OpenSSH で用途と署名者を固定した Ed25519 署名を検証する。"""

import base64
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


_SIGNER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@-]*")


def validate_ed25519_public_key(key):
    if not isinstance(key, str) or not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]{68}", key):
        raise ValueError("expected a canonical ssh-ed25519 evaluator public key")
    blob = base64.b64decode(key.split()[1], validate=True)
    if not blob.startswith(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20") or len(blob) != 51:
        raise ValueError("invalid ssh-ed25519 evaluator public key")


def verify(public_key, message, signature, *, namespace, principal):
    validate_ed25519_public_key(public_key)
    if (not isinstance(signature, str) or len(signature) > 4096 or not signature.isascii()
            or not signature.startswith("-----BEGIN SSH SIGNATURE-----\n")
            or not signature.endswith("\n-----END SSH SIGNATURE-----")):
        raise ValueError("invalid evaluator signature encoding")
    if not isinstance(namespace, str) or not _SIGNER_NAME.fullmatch(namespace):
        raise ValueError("invalid SSH signature namespace")
    if not isinstance(principal, str) or not _SIGNER_NAME.fullmatch(principal):
        raise ValueError("invalid SSH signature principal")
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
        signers.write_bytes(f'{principal} namespaces="{namespace}" {public_key}\n'.encode("ascii"))
        signature_file = Path(directory) / "proof.sig"
        signature_file.write_bytes((signature + "\n").encode("ascii"))
        result = subprocess.run([str(executable), "-Y", "verify", "-f", str(signers), "-I", principal,
                                 "-n", namespace, "-s", str(signature_file)], input=message,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
    if result.returncode != 0:
        raise ValueError("evaluator signature could not be verified with the registered key")
