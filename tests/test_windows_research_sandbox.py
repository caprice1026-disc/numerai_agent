import os
from pathlib import Path
import tempfile
import unittest

from types import SimpleNamespace

from orchestrator.windows_research_sandbox import _verify_native_budget, native_budget_config, stage, synthetic_test_session, verify_staged


class WorkspaceStagingTests(unittest.TestCase):
    def test_native_budget_requires_exact_effective_configuration(self):
        config = native_budget_config(1000)
        codex = SimpleNamespace(_client=SimpleNamespace(_request_raw=lambda *args: {"config": {"features": {"rollout_budget": config}}}))
        _verify_native_budget(codex, Path("."), 1000)
        config["enabled"] = False
        with self.assertRaisesRegex(RuntimeError, "does not match"):
            _verify_native_budget(codex, Path("."), 1000)
        for value in (0, 1, True, 1000001):
            with self.subTest(value=value), self.assertRaises(ValueError):
                native_budget_config(value)

    def test_rejects_invalid_paths_and_changed_or_linked_files(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            for name in ("../secret", "a\\secret", "/absolute", "CON.txt", "dir/../secret"):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    stage(parent, {name: b"test"})
            workspace, manifest = stage(parent, {"src/model.py": b"approved"})
            verify_staged(workspace, manifest)
            extra = workspace / "extra"
            extra.mkdir()
            with self.assertRaisesRegex(ValueError, "unexpected directory"):
                verify_staged(workspace, manifest)
            extra.rmdir()
            file = workspace / "src/model.py"
            file.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "hash"):
                verify_staged(workspace, manifest)
            file.unlink()
            source = parent / "other.txt"
            source.write_bytes(b"approved")
            os.link(source, file)
            with self.assertRaisesRegex(ValueError, "hardlinked"):
                verify_staged(workspace, manifest)


@unittest.skipUnless(os.name == "nt" and os.environ.get("NUMERAI_TEST_WINDOWS_SANDBOX") == "1", "Windows MXC integration is opt-in")
class WindowsSandboxIntegrationTests(unittest.TestCase):
    def test_sdk_preflight_uses_fresh_workspace(self):
        with tempfile.TemporaryDirectory() as directory:
            with synthetic_test_session(directory, {"input.txt": b"safe"}, native_limit=1000) as (_, thread, workspace, manifest):
                self.assertTrue(thread.id)
                self.assertEqual((workspace / "input.txt").read_bytes(), b"safe")
                verify_staged(workspace, manifest)


if __name__ == "__main__":
    unittest.main()
