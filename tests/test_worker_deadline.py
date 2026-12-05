import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from orchestrator.worker_deadline import run_deadlined


HANG = """import sys
if sys.stdin.buffer.read(1) != b'1':
    raise SystemExit(2)
import json, os, subprocess, time
from pathlib import Path
child = subprocess.Popen([sys.executable, '-S', '-c', 'import time; time.sleep(15)'])
path = Path(sys.argv[1])
temp = path.with_suffix('.tmp')
temp.write_text(json.dumps([os.getpid(), child.pid]), encoding='ascii')
temp.replace(path)
time.sleep(15)
"""


class WorkerDeadlineTests(unittest.TestCase):
    def test_starts_gated_worker_before_deadline(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "output.txt"
            worker = ("import sys; from pathlib import Path; "
                      "assert sys.stdin.buffer.read(1) == b'1'; Path(sys.argv[1]).write_text('done')")
            run_deadlined([sys._base_executable, "-S", "-c", worker, str(output)], time.monotonic() + 5)
            self.assertEqual(output.read_text(), "done")

    @unittest.skipUnless(os.name == "nt", "verifies Windows Job membership and cleanup")
    def test_deadline_stops_worker_and_descendant(self):
        with tempfile.TemporaryDirectory() as directory:
            pid_file = Path(directory) / "pids.json"
            deadline = time.monotonic() + 3
            with self.assertRaisesRegex(TimeoutError, "local trial deadline elapsed"):
                run_deadlined([sys._base_executable, "-S", "-c", HANG, str(pid_file)], deadline)
            self.assertLess(time.monotonic(), deadline + 5)
            for pid in json.loads(pid_file.read_bytes()):
                self.assert_exited(pid)

    @unittest.skipUnless(os.name == "nt", "verifies Windows Job kill on close")
    def test_controller_exit_stops_worker_and_descendant(self):
        with tempfile.TemporaryDirectory() as directory:
            pid_file = Path(directory) / "pids.json"
            supervisor = ("import sys, time; from orchestrator.worker_deadline import run_deadlined; "
                          "run_deadlined([sys.executable, '-S', '-c', sys.argv[1], sys.argv[2]], time.monotonic() + 12)")
            with subprocess.Popen([sys._base_executable, "-c", supervisor, HANG, str(pid_file)]) as process:
                try:
                    until = time.monotonic() + 5
                    while not pid_file.is_file() and time.monotonic() < until:
                        time.sleep(0.02)
                    pids = json.loads(pid_file.read_bytes())
                finally:
                    process.kill()
                    process.wait(timeout=5)
                for pid in pids:
                    self.assert_exited(pid)

    def assert_exited(self, pid):
        import _winapi

        try:
            handle = _winapi.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        except OSError as exc:
            self.assertEqual(exc.winerror, 87)  # process no longer exists
            return
        try:
            self.assertEqual(_winapi.WaitForSingleObject(handle, 5000), 0)
        finally:
            _winapi.CloseHandle(handle)
