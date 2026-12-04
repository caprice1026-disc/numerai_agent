import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from orchestrator.isolated_toy import run
from registry.store import Registry


@unittest.skipUnless(os.environ.get("NUMERAI_TEST_HOSTED") == "1", "local hosted image required")
class IsolatedToyTests(unittest.TestCase):
    def test_recovers_after_training_without_running_twice(self):
        image = subprocess.check_output(["docker", "image", "inspect", "numerai-toy-runner:local", "--format", "{{.Id}}"], text=True).strip()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            name = "numerai-toy-" + hashlib.sha256(str(root).encode()).hexdigest()[:24]
            try:
                with patch("orchestrator.isolated_toy.score", side_effect=RuntimeError("controller stopped")):
                    with self.assertRaisesRegex(RuntimeError, "controller stopped"):
                        run(root, image)
                started = subprocess.check_output(["docker", "inspect", "--format", "{{.State.StartedAt}}", name], text=True).strip()
                registry = Registry(root / "registry.sqlite")
                try:
                    self.assertEqual(registry.get_attempt("isolated-training")["status"], "succeeded")
                    self.assertEqual(registry.get_trial("isolated-synthetic-v1")["state"], "running")
                finally:
                    registry.close()
                self.assertNotIn("target", (root / "input/validation.csv").read_text(encoding="utf-8").splitlines()[0])
                metrics = run(root, image)
                self.assertLess(metrics["mean_difference"], 0)
                self.assertEqual(started, subprocess.check_output(["docker", "inspect", "--format", "{{.State.StartedAt}}", name], text=True).strip())
                with patch("orchestrator.isolated_toy.execute", side_effect=AssertionError("must use cached result")):
                    self.assertEqual(metrics, run(root, image))
                registry = Registry(root / "registry.sqlite")
                try:
                    Path(registry.get_artifact("isolated-metrics")["path"]).unlink()
                finally:
                    registry.close()
                with self.assertRaisesRegex(RuntimeError, "artifact"):
                    run(root, image)
            finally:
                subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)


if __name__ == "__main__":
    unittest.main()
