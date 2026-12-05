from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import unittest

from deployment.handoff import NAMESPACE, handoff_payload


ROOT = Path(__file__).resolve().parents[1]
MODULES = ("deployment/__init__.py", "deployment/handoff.py", "registry/__init__.py", "registry/ssh_signatures.py",
           "registry/store.py")
DESTINATION = ("fixture-request", "fixture-model", "1413")
TMPFS = "rw,nosuid,nodev,noexec,size=16m,mode=1777"

RECEIVER = """
import os
from pathlib import Path
import runpy
import sys

assert (os.geteuid(), os.getegid()) == (65534, 65534), "receiver must use the fixed non-root identity"
status = dict(line.split(':', 1) for line in Path('/proc/self/status').read_text().splitlines() if ':' in line)
assert all(int(status[key].strip(), 16) == 0 for key in ('CapEff', 'CapPrm', 'CapBnd')), "receiver has capabilities"
assert status['NoNewPrivs'].strip() == '1', "receiver can gain privileges"
assert {path.name for path in Path('/sys/class/net').iterdir()} == {'lo'}, "unexpected network interface"

mounts = {}
for line in Path('/proc/self/mountinfo').read_text().splitlines():
    fields = line.split()
    mounts[fields[4]] = (set(fields[5].split(',')), fields[fields.index('-') + 1])
assert all('ro' in mounts[path][0] for path in ('/', '/receiver')), "receiver filesystem is writable"
tmp_options, tmp_type = mounts['/tmp']
assert tmp_type == 'tmpfs' and {'rw', 'nosuid', 'nodev', 'noexec'} <= tmp_options, "unexpected receiver scratch mount"
assert {path.name for path in Path('/receiver').iterdir()} == {
    'candidate.pkl', 'handoff.json', 'handoff.sig', 'evaluator.pub', 'deployment', 'registry'
}, "receiver got unexpected files"
for name in ('labels-canary.tsv', 'registry-canary.sqlite'):
    try:
        with Path('/evaluator', name).open('rb'):
            raise AssertionError("receiver can open a synthetic evaluator-only file")
    except (FileNotFoundError, PermissionError):
        pass

sys.path.insert(0, '/receiver')
runpy.run_module('deployment.handoff', run_name='__main__', alter_sys=True)
"""


def docker(*args, check=True):
    return subprocess.run(["docker", *args], capture_output=True, text=True, encoding="utf-8",
                          check=check, timeout=40)


@unittest.skipUnless(os.environ.get("NUMERAI_DEPLOYMENT_RECEIVER_IMAGE"), "local deployment receiver image is opt-in")
@unittest.skipUnless(shutil.which("ssh-keygen"), "local OpenSSH is needed to sign the fixture")
class DeploymentReceiverIsolationTests(unittest.TestCase):
    def test_non_root_receiver_verifies_only_the_transferred_bundle(self):
        image = os.environ["NUMERAI_DEPLOYMENT_RECEIVER_IMAGE"]
        image_id = docker("image", "inspect", "--format", "{{.Id}}", image).stdout.strip()
        self.assertRegex(image_id, r"^sha256:[0-9a-f]{64}$")
        with tempfile.TemporaryDirectory(prefix="numerai-receiver-") as directory:
            root = Path(directory).resolve()
            receiver = root / "receiver"
            statement = self.stage_fixture(receiver, root / "evaluator")
            container = docker(
                "create", "--pull=never", "--user", "65534:65534", "--network", "none", "--read-only",
                "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--no-healthcheck",
                "--tmpfs", f"/tmp:{TMPFS}", "--env", "TMPDIR=/tmp", "--workdir", "/receiver",
                "--mount", f"type=bind,source={receiver},target=/receiver,readonly",
                "--entrypoint", "python3", image_id, "-I", "-B", "-c", RECEIVER,
                "/receiver/handoff.json", "/receiver/handoff.sig", "/receiver/evaluator.pub", "/receiver/candidate.pkl",
                *DESTINATION,
            ).stdout.strip()
            try:
                self.assert_boundary(container, image_id)
                verified = docker("start", "-a", container, check=False)
                self.assertEqual(verified.returncode, 0, verified.stderr)
                self.assertEqual(json.loads(verified.stdout), statement)

                (receiver / "candidate.pkl").write_bytes(b"changed synthetic transfer")
                rejected = docker("start", "-a", container, check=False)
                self.assertEqual(rejected.returncode, 1, rejected.stderr)
                self.assertIn("package SHA-256 differs", rejected.stderr)
                self.assertEqual(rejected.stdout, "")
            finally:
                docker("rm", "-f", container, check=False)

    def stage_fixture(self, receiver, evaluator):
        evaluator.mkdir()
        (evaluator / "labels-canary.tsv").write_text("synthetic\t0.5\n", encoding="utf-8")
        with closing(sqlite3.connect(evaluator / "registry-canary.sqlite")) as database:
            database.execute("CREATE TABLE canary (label REAL NOT NULL)")
            database.execute("INSERT INTO canary VALUES (0.5)")
            database.commit()
        key = evaluator / "evaluator"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
                       capture_output=True, check=True, timeout=10)
        fixture = b"synthetic non-executable submission package"
        statement = {"version": 1, "scope": "deployment_preparation", "request_id": DESTINATION[0],
                     "model_id": DESTINATION[1], "round_number": int(DESTINATION[2]), "candidate_id": "a" * 64,
                     "holdout_query_id": "fixture-holdout", "package_sha256": hashlib.sha256(fixture).hexdigest(),
                     "spec_sha256": "b" * 64, "holdout_receipt_sha256": "c" * 64, "scoring_proof_sha256": "d" * 64}
        payload = handoff_payload(statement)
        signed = subprocess.run(["ssh-keygen", "-Y", "sign", "-f", str(key), "-n", NAMESPACE],
                                input=payload, capture_output=True, check=True, timeout=10)
        receiver.mkdir()
        (receiver / "candidate.pkl").write_bytes(fixture)
        (receiver / "handoff.json").write_bytes(payload)
        (receiver / "handoff.sig").write_bytes(signed.stdout)
        shutil.copyfile(key.with_suffix(".pub"), receiver / "evaluator.pub")
        for module in MODULES:
            output = receiver / module
            output.parent.mkdir(exist_ok=True)
            shutil.copyfile(ROOT / module, output)
        if os.name == "posix":
            receiver.chmod(0o755)
            for path in receiver.rglob("*"):
                path.chmod(0o755 if path.is_dir() else 0o644)
        return statement

    def assert_boundary(self, container, image_id):
        info, = json.loads(docker("container", "inspect", container).stdout)
        host = info["HostConfig"]
        self.assertEqual(info["Image"], image_id)
        self.assertEqual(info["Config"]["User"], "65534:65534")
        self.assertEqual(host["NetworkMode"], "none")
        self.assertTrue(host["ReadonlyRootfs"])
        self.assertFalse(host["Privileged"])
        self.assertFalse(host["CapAdd"])
        self.assertEqual(host["CapDrop"], ["ALL"])
        self.assertIn("no-new-privileges", host["SecurityOpt"])
        self.assertEqual(host["Tmpfs"], {"/tmp": TMPFS})
        self.assertEqual([(item["Type"], item["Destination"], item["RW"]) for item in info["Mounts"]],
                         [("bind", "/receiver", False)])
