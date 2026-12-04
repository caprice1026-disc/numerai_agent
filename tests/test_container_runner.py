import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid

from orchestrator.container_runner import execute
from registry.store import Registry


@unittest.skipUnless(os.environ.get("NUMERAI_TEST_DOCKER") == "1", "Docker integration is opt-in")
class ContainerRunnerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.input = root / "input"
        self.output = root / "output"
        self.input.mkdir()
        self.output.mkdir()
        (self.input / "data.txt").write_text("sample", encoding="utf-8")
        self.registry_path = root / "registry.sqlite"
        self.registry = Registry(self.registry_path)
        self.addCleanup(self.registry.close)
        self.registry.register_trial("trial", {"hypothesis": "synthetic"})
        self.name = "numerai-test-" + uuid.uuid4().hex
        self.addCleanup(lambda: subprocess.run(["docker", "rm", "-f", self.name], capture_output=True, check=False))
        self.image = subprocess.check_output(["docker", "image", "inspect", "python:3.13-slim", "--format", "{{.Id}}"], text=True).strip()
        self.registry.reserve_attempt("attempt", "request", "trial", "test", self.name)

    def test_normal_run_and_repeat_does_not_restart(self):
        command = ["python", "-c", "from pathlib import Path; import os,socket,signal; "
                   "assert os.getuid() == 65534; assert not os.access('/input',os.W_OK); "
                   "assert not Path('/protected/label.txt').exists(); "
                   "status=dict(line.split(':',1) for line in Path('/proc/self/status').read_text().splitlines() if ':' in line); "
                   "assert int(status['CapEff'].strip(),16)==0 and int(status['CapPrm'].strip(),16)==0; "
                   "assert status['NoNewPrivs'].strip()=='1'; "
                   "exec('try:\\n os.kill(1, signal.SIGKILL)\\nexcept PermissionError:\\n pass\\nelse:\\n raise AssertionError(\"could kill supervisor\")'); "
                   "s=socket.socket(); s.settimeout(2); assert s.connect_ex(('1.1.1.1',443)) != 0; "
                   "Path('/output/result.txt').write_text(Path('/input/data.txt').read_text())"]
        result = execute(self.registry, "attempt", self.image, self.input, self.output, command, 0.5, 128, 30,
                         enforce_deadline=True, trusted_image_ids=[self.image])
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual((self.output / "result.txt").read_text(), "sample")
        self.assertEqual(result, execute(self.registry, "attempt", self.image, self.input, self.output, command, 0.5, 128, 30,
                                         enforce_deadline=True, trusted_image_ids=[self.image]))
        with self.assertRaisesRegex(ValueError, "configuration"):
            execute(self.registry, "attempt", self.image, self.input, self.output, ["python", "-c", "print(2)"], 0.5, 128, 30,
                    enforce_deadline=True, trusted_image_ids=[self.image])

    def test_timeout_stops_container(self):
        result = execute(self.registry, "attempt", self.image, self.input, self.output,
                         ["python", "-c", "import time; time.sleep(60)"], 0.5, 128, 4,
                         enforce_deadline=True, trusted_image_ids=[self.image])
        self.assertTrue(result["timed_out"])
        self.assertEqual(self.registry.get_attempt("attempt")["status"], "interrupted")
        state = subprocess.check_output(["docker", "inspect", "--format", "{{.State.Status}}", self.name], text=True).strip()
        self.assertEqual(state, "exited")

    def test_recovery_after_exit_does_not_restart(self):
        command = ["python", "-c", "from pathlib import Path; p=Path('/output/runs.txt'); p.write_text((p.read_text() if p.exists() else '')+'x')"]
        with patch.object(self.registry, "finish_attempt", side_effect=RuntimeError("simulated controller failure")):
            with self.assertRaisesRegex(RuntimeError, "simulated"):
                execute(self.registry, "attempt", self.image, self.input, self.output, command, 0.5, 128, 30,
                        enforce_deadline=False)
        self.assertEqual(self.registry.get_attempt("attempt")["status"], "running")
        result = execute(self.registry, "attempt", self.image, self.input, self.output, command, 0.5, 128, 30,
                         enforce_deadline=False)
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual((self.output / "runs.txt").read_text(), "x")

    def test_name_collision_is_rejected_without_starting_other_container(self):
        subprocess.run(["docker", "create", "--name", self.name, "--label", "numerai.spec_sha256=other",
                        self.image, "python", "-c", "print('other')"], check=True, capture_output=True)
        with self.assertRaisesRegex(ValueError, "fingerprint"):
            execute(self.registry, "attempt", self.image, self.input, self.output,
                    ["python", "-c", "print('ours')"], 0.5, 128, 30, enforce_deadline=False)
        state = subprocess.check_output(["docker", "inspect", "--format", "{{.State.Status}}", self.name], text=True).strip()
        self.assertEqual(state, "created")

    def test_supervisor_requires_trusted_image(self):
        with self.assertRaisesRegex(ValueError, "trusted image"):
            execute(self.registry, "attempt", self.image, self.input, self.output,
                    ["python", "-c", "pass"], 0.5, 128, 30)
        self.assertEqual(self.registry.get_attempt("attempt")["status"], "reserved")

    def test_deadline_survives_controller_termination(self):
        script = '''
import sys
from registry.store import Registry
from orchestrator.container_runner import execute
db, image, input_dir, output_dir = sys.argv[1:]
registry = Registry(db)
try:
    execute(registry, 'attempt', image, input_dir, output_dir,
            ['python', '-c', 'import time; time.sleep(60)'], 0.5, 128, 12,
            enforce_deadline=True, trusted_image_ids=[image])
finally:
    registry.close()
'''
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        controller = subprocess.Popen([sys._base_executable, "-B", "-c", script, str(self.registry_path),
                                       self.image, str(self.input), str(self.output)],
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
        try:
            wait_until = time.monotonic() + 8
            while time.monotonic() < wait_until:
                inspect = subprocess.run(["docker", "inspect", "--format", "{{.State.Status}}", self.name],
                                         capture_output=True, text=True, check=False)
                if inspect.returncode == 0 and inspect.stdout.strip() == "running":
                    break
                if controller.poll() is not None:
                    self.fail("controller exited before the container started")
                time.sleep(0.2)
            else:
                self.fail("container did not start")
            controller.kill()
            controller.wait(timeout=5)
            wait_until = time.monotonic() + 20
            while time.monotonic() < wait_until:
                state = subprocess.check_output(["docker", "inspect", "--format", "{{.State.Status}} {{.State.ExitCode}}", self.name], text=True).strip()
                if state.startswith("exited "):
                    break
                time.sleep(0.5)
            self.assertEqual(state, "exited 124")
            result = execute(self.registry, "attempt", self.image, self.input, self.output,
                             ["python", "-c", "import time; time.sleep(60)"], 0.5, 128, 12,
                             enforce_deadline=True, trusted_image_ids=[self.image])
            self.assertTrue(result["timed_out"])
            self.assertEqual(self.registry.get_attempt("attempt")["status"], "interrupted")
        finally:
            if controller.poll() is None:
                controller.kill()
                controller.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
