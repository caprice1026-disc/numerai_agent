import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import uuid

from deployment.handoff import NAMESPACE, handoff_payload
from registry.store import _json
from test_deployment_receiver_isolation import docker
from test_model_upload import MODEL_ID, PACKAGE, PACKAGE_SHA, REQUEST_ID, ROUND_NUMBER, SPEC, UPLOAD_ID


ROOT = Path(__file__).resolve().parents[1]
EVALUATOR_UID = 10001
SENDER_UID = 65534
SHARED_GID = 11000
COMMON_MODULES = ("deployment/__init__.py", "deployment/authority.py", "deployment/handoff.py", "deployment/model_upload.py",
                  "registry/__init__.py", "registry/store.py", "registry/ssh_signatures.py")
EVALUATOR_MODULES = ("deployment/ledger.py", "evaluation/__init__.py", "evaluation/holdout.py", "evaluation/deployment_claim.py",
                     "evaluation/upload_authority.py")
SENDER_MODULES = ("deployment/submit_model.py", "deployment/upload_transport.py")
SECURITY = ("--pull=never", "--network", "none", "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges")

INITIALIZE = """
import os
for path, mode in (('/authority', 0o2750), ('/private', 0o700)):
    os.chown(path, 10001, 11000)
    os.chmod(path, mode)
"""

EVALUATOR = """
from contextlib import closing
import json
import os
from pathlib import Path
import signal
import socket
import sys

assert (os.geteuid(), os.getegid()) == (10001, 11000)
assert {name for _, name in socket.if_nameindex()} == {'lo'}
sys.path.insert(0, '/code')
from deployment.ledger import DeploymentLedger
from evaluation.upload_authority import serve_upload_authority
from registry.store import Registry

class SyntheticLedger(DeploymentLedger):
    def _check_holdout(self, candidate_id, query_id):
        pass

    def _check_package(self, candidate_id, package_sha256):
        pass

fixture = json.loads(Path('/code/fixture.json').read_bytes())
statement, spec = fixture['statement'], fixture['spec']
private = Path('/private')
database = private / 'registry.sqlite'
new = not database.exists()
with closing(Registry(database)) as registry:
    ledger = SyntheticLedger(registry)
    request = statement['request_id']
    if new:
        (private / 'labels-canary.txt').write_bytes(b'synthetic labels only the evaluator may read')
        (private / 'log-canary.txt').write_bytes(b'synthetic private evaluator log')
        ledger.prepare(request, statement['model_id'], statement['round_number'], statement['candidate_id'],
                       statement['holdout_query_id'], statement['package_sha256'], spec)
        registry.connection.execute('CREATE TABLE holdout_queries (query_id TEXT, receipt_sha256 TEXT)')
        registry.connection.execute('CREATE TABLE holdout_scoring_proofs (query_id TEXT, sha256 TEXT)')
        query = statement['holdout_query_id']
        registry.connection.execute('INSERT INTO holdout_queries VALUES (?, ?)', (query, statement['holdout_receipt_sha256']))
        registry.connection.execute('INSERT INTO holdout_scoring_proofs VALUES (?, ?)', (query, statement['scoring_proof_sha256']))
    if sys.argv[1] == 'inspect':
        state = ledger.get_request(request)
        print(json.dumps([state['state'], state['remote_id']]))
    else:
        def stop(signal_number, frame):
            raise SystemExit(0)

        signal.signal(signal.SIGTERM, stop)
        serve_upload_authority(ledger, '/authority/submit.sock', request, 65534)
"""

READY = """
from pathlib import Path
import stat
import time

socket = Path('/authority/submit.sock')
deadline = time.monotonic() + 10
while not socket.is_socket() or stat.S_IMODE(socket.stat().st_mode) != 0o660:
    if time.monotonic() > deadline:
        raise RuntimeError('evaluator socket did not start')
    time.sleep(0.05)
info = socket.stat()
assert info.st_uid == 10001 and info.st_gid == 11000 and stat.S_IMODE(info.st_mode) == 0o660
"""

SENDER = """
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import socket
import sys
from unittest.mock import patch

mode = sys.argv[1]
assert (os.geteuid(), os.getegid()) == (65533 if mode == 'wrong-uid' else 65534, 11000)
assert {name for _, name in socket.if_nameindex()} == {'lo'}
assert not Path('/var/run/docker.sock').exists()
assert {'NUMERAI_PUBLIC_ID', 'NUMERAI_SECRET_KEY', 'NUMERAI_MCP_AUTH'}.isdisjoint(os.environ)
assert {path.name for path in Path('/authority').iterdir()} == {'submit.sock'}
for name in ('registry.sqlite', 'labels-canary.txt', 'log-canary.txt'):
    try:
        with Path('/private', name).open('rb'):
            raise AssertionError('sender read a protected evaluator file')
    except (FileNotFoundError, PermissionError):
        pass

sys.path.insert(0, '/code')
from deployment import submit_model
from deployment.authority import UploadAuthorityClient

code = Path('/code')
fixture = json.loads((code / 'fixture.json').read_bytes())
statement, spec = fixture['statement'], fixture['spec']
authority = UploadAuthorityClient('/authority/submit.sock', 10001, timeout=4)

def unavailable(action):
    try:
        action()
    except RuntimeError as error:
        assert str(error) == 'upload authority unavailable'
    else:
        raise AssertionError('unexpected authority approval')

if mode == 'wrong-uid':
    unavailable(lambda: authority.claim_upload(statement, spec))
    print(json.dumps({'denied': 'uid'}))
    sys.exit(0)

unavailable(lambda: authority.claim_upload({**statement, 'request_id': 'other-request'}, spec))
unavailable(lambda: UploadAuthorityClient('/authority/submit.sock', 10002, timeout=4).claim_upload(statement, spec))

class FakeTransport:
    def __init__(self):
        self.calls = []

    def check_round(self, number, identifier):
        assert (number, identifier) == (statement['round_number'], spec['round_id'])

    def authorize(self, model_id, filename):
        assert (model_id, filename) == (statement['model_id'], statement['package_sha256'] + '.pkl')
        self.calls.append('authorize')
        return 'fixture/candidate.pkl', 'synthetic-storage'

    def put(self, url, content):
        assert (url, content) == ('synthetic-storage', (code / 'candidate.pkl').read_bytes())
        self.calls.append('put')

    def register(self, model_id, filename, data_version_id, docker_image_id):
        assert (model_id, filename, data_version_id, docker_image_id) == (
            statement['model_id'], 'fixture/candidate.pkl', spec['data_version_id'], spec['docker_image_id'])
        self.calls.append('register')
        return fixture['upload_id']

transport = FakeTransport()
files = ('handoff.json', 'handoff.sig', 'trusted.pub', 'candidate.pkl', 'request-spec.json')
arguments = ['send', *(str(code / name) for name in files), statement['request_id'], statement['model_id'],
             str(statement['round_number']), '--authority-socket', '/authority/submit.sock', '--evaluator-uid', '10001']
stdout, stderr = io.StringIO(), io.StringIO()
with (patch.dict(os.environ, NUMERAI_PUBLIC_ID='synthetic-public', NUMERAI_SECRET_KEY='synthetic-private'),
      patch.object(submit_model, 'NumeraiUploadTransport', return_value=transport),
      redirect_stdout(stdout), redirect_stderr(stderr)):
    exit_code = submit_model.main(arguments)
output = json.loads(stdout.getvalue()) if stdout.getvalue() else None
print(json.dumps({'exit_code': exit_code, 'output': output, 'stderr': stderr.getvalue(), 'transport': transport.calls}))
"""


@unittest.skipUnless(os.getenv("NUMERAI_DEPLOYMENT_RECEIVER_IMAGE"), "local Linux authority integration is opt-in")
@unittest.skipUnless(shutil.which("ssh-keygen"), "local OpenSSH is needed only for the synthetic handoff")
class UploadAuthorityIsolationTests(unittest.TestCase):
    def test_signed_sender_uses_only_local_socket_and_tracking_survives_evaluator_restart(self):
        image = docker("image", "inspect", "--format", "{{.Id}}", os.environ["NUMERAI_DEPLOYMENT_RECEIVER_IMAGE"]).stdout.strip()
        self.assertRegex(image, r"^sha256:[0-9a-f]{64}$")
        temporary = tempfile.TemporaryDirectory(prefix="numerai-authority-")
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        evaluator_code, sender_code = self.stage_synthetic_fixture(root)
        socket_volume = self.volume("socket")
        private_volume = self.volume("private")
        socket_mount = f"type=volume,source={socket_volume},target=/authority,volume-nocopy"
        private_mount = f"type=volume,source={private_volume},target=/private,volume-nocopy"
        docker("run", "--rm", *SECURITY, "--user", "0:0", "--cap-add", "CHOWN", "--cap-add", "FOWNER", "--cap-add", "FSETID",
               "--mount", socket_mount, "--mount", private_mount, "--entrypoint", "python3", image, "-I", "-B", "-c", INITIALIZE)

        evaluator = self.container(image, evaluator_code, EVALUATOR_UID, (socket_mount, private_mount), EVALUATOR, "serve")
        docker("start", evaluator)
        self.wait_for_socket(evaluator)
        self.assert_boundary(evaluator, image, EVALUATOR_UID,
                             {"/authority": ("volume", True, socket_volume), "/private": ("volume", True, private_volume)})

        mounts = (socket_mount + ",readonly",)
        wrong_uid = self.container(image, sender_code, SENDER_UID - 1, mounts, SENDER, "wrong-uid")
        self.assert_boundary(wrong_uid, image, SENDER_UID - 1, {"/authority": ("volume", False, socket_volume)})
        self.assertEqual(self.run_sender(wrong_uid), {"denied": "uid"})
        self.assertEqual(self.read_state(evaluator), ["prepared", None])

        sender = self.container(image, sender_code, SENDER_UID, mounts, SENDER, "send")
        self.assert_boundary(sender, image, SENDER_UID, {"/authority": ("volume", False, socket_volume)})
        identity = {"request_id": REQUEST_ID, "model_id": MODEL_ID, "round_number": ROUND_NUMBER, "package_sha256": PACKAGE_SHA}
        self.assertEqual(self.run_sender(sender), {"exit_code": 0, "output": {**identity, "status": "tracking", "upload_id": UPLOAD_ID},
                                                  "stderr": "", "transport": ["authorize", "put", "register"]})
        self.assertEqual(self.read_state(evaluator), ["tracking", UPLOAD_ID])

        docker("stop", "--time", "5", evaluator)
        docker("start", evaluator)
        self.wait_for_socket(evaluator)
        self.assertEqual(self.read_state(evaluator), ["tracking", UPLOAD_ID])
        self.assertEqual(self.run_sender(sender), {"exit_code": 1, "output": {**identity, "status": "not_claimed"},
                                                  "stderr": "", "transport": []})
        self.assertEqual(self.read_state(evaluator), ["tracking", UPLOAD_ID])

    def stage_synthetic_fixture(self, root):
        evaluator, sender = root / "evaluator", root / "sender"
        statement = {"version": 1, "scope": "deployment_preparation", "request_id": REQUEST_ID, "model_id": MODEL_ID,
                     "round_number": ROUND_NUMBER, "candidate_id": "b" * 64, "holdout_query_id": "synthetic-query",
                     "package_sha256": PACKAGE_SHA, "spec_sha256": hashlib.sha256(_json(SPEC).encode()).hexdigest(),
                     "holdout_receipt_sha256": "c" * 64, "scoring_proof_sha256": "d" * 64}
        fixture = _json({"statement": statement, "spec": SPEC, "upload_id": UPLOAD_ID}).encode("utf-8")
        for directory, modules in ((evaluator, COMMON_MODULES + EVALUATOR_MODULES), (sender, COMMON_MODULES + SENDER_MODULES)):
            directory.mkdir()
            (directory / "fixture.json").write_bytes(fixture)
            for name in modules:
                destination = directory / name
                destination.parent.mkdir(exist_ok=True)
                shutil.copyfile(ROOT / name, destination)

        evaluator_key = root / "fixture-key"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(evaluator_key)],
                       check=True, capture_output=True, timeout=10)
        payload = handoff_payload(statement)
        signed = subprocess.run(["ssh-keygen", "-Y", "sign", "-f", str(evaluator_key), "-n", NAMESPACE], input=payload,
                                check=True, capture_output=True, timeout=10)
        public_key = " ".join(evaluator_key.with_suffix(".pub").read_text(encoding="ascii").split()[:2])
        (sender / "handoff.json").write_bytes(payload)
        (sender / "handoff.sig").write_bytes(signed.stdout)
        (sender / "trusted.pub").write_text(public_key, encoding="ascii")
        (sender / "candidate.pkl").write_bytes(PACKAGE)
        (sender / "request-spec.json").write_text(_json(SPEC), encoding="utf-8")
        if os.name == "posix":
            for directory in (evaluator, sender):
                directory.chmod(0o755)
                for path in directory.rglob("*"):
                    path.chmod(0o755 if path.is_dir() else 0o644)
        return evaluator, sender

    def volume(self, role):
        name = f"numerai-eval-authority-{role}-{uuid.uuid4().hex}"
        self.assertEqual(docker("volume", "create", name).stdout.strip(), name)
        self.addCleanup(docker, "volume", "rm", name, check=False)
        return name

    def container(self, image, code, uid, mounts, program, mode):
        args = [arg for mount in mounts for arg in ("--mount", mount)]
        identifier = docker("create", *SECURITY, "--user", f"{uid}:{SHARED_GID}", "--tmpfs",
                            "/tmp:rw,nosuid,nodev,noexec,size=16m,mode=1777", "--mount",
                            f"type=bind,source={code},target=/code,readonly", *args, "--entrypoint", "python3", image,
                            "-I", "-B", "-c", program, mode).stdout.strip()
        self.addCleanup(docker, "rm", "-f", identifier, check=False)
        return identifier

    def assert_boundary(self, container, image, uid, mounts):
        info, = json.loads(docker("container", "inspect", container).stdout)
        config = info["HostConfig"]
        self.assertEqual(info["Image"], image)
        self.assertEqual(info["Config"]["User"], f"{uid}:{SHARED_GID}")
        self.assertEqual(config["NetworkMode"], "none")
        self.assertTrue(config["ReadonlyRootfs"])
        self.assertFalse(config["Privileged"])
        self.assertFalse(config["CapAdd"])
        self.assertEqual(config["CapDrop"], ["ALL"])
        self.assertIn("no-new-privileges", config["SecurityOpt"])
        self.assertEqual({item["Destination"]: (item["Type"], item["RW"], item.get("Name")) for item in info["Mounts"]},
                         {"/code": ("bind", False, None), **mounts})

    def wait_for_socket(self, evaluator):
        result = docker("exec", evaluator, "python3", "-I", "-B", "-c", READY, check=False)
        if result.returncode != 0:
            log = docker("logs", evaluator, check=False)
            self.fail(result.stderr + log.stderr)

    def read_state(self, evaluator):
        result = docker("exec", evaluator, "python3", "-I", "-B", "-c", EVALUATOR, "inspect")
        return json.loads(result.stdout)

    def run_sender(self, sender):
        result = docker("start", "-a", sender, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)
