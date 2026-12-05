import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest

from orchestrator.real_research_comparison import verified_baseline


@unittest.skipUnless(os.environ.get("NUMERAI_TEST_REAL") == "1", "real snapshot and Docker image are opt-in")
class RealResearchComparisonTests(unittest.TestCase):
    def test_baseline_inputs_reject_changed_settings_before_starting_job(self):
        root = Path(__file__).resolve().parent.parent
        source = root / "runs/real-research-baseline-20261205"
        image = "sha256:2800bce042b00ae15272b321529d45b3c3ab12ebd16bdcca8c90da58fac6a057"
        temp_root = Path(tempfile.gettempdir()).resolve()
        with tempfile.TemporaryDirectory(dir=temp_root) as directory:
            self.assertEqual(Path(directory).resolve().parent, temp_root)
            copied = Path(directory) / "baseline"
            copied.mkdir()
            shutil.copytree(source / "input", copied / "input")
            settings_path = copied / "input/settings.json"
            settings = json.loads(settings_path.read_text(encoding="utf-8"))
            settings["seed"] = 8
            settings_path.write_text(json.dumps(settings), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "baseline settings changed"):
                verified_baseline(copied, image)

    def test_changed_baseline_predictions_are_rejected(self):
        root = Path(__file__).resolve().parent.parent
        source = root / "runs/real-research-baseline-20261205"
        image = "sha256:2800bce042b00ae15272b321529d45b3c3ab12ebd16bdcca8c90da58fac6a057"
        temp_root = Path(tempfile.gettempdir()).resolve()
        with tempfile.TemporaryDirectory(dir=temp_root) as directory:
            self.assertEqual(Path(directory).resolve().parent, temp_root)
            copied = Path(directory) / "baseline"
            copied.mkdir()
            shutil.copytree(source / "input", copied / "input")
            shutil.copytree(source / "output", copied / "output")
            shutil.copy2(source / "registry.sqlite", copied / "registry.sqlite")
            shutil.copy2(source / "report.json", copied / "report.json")
            with (copied / "output/predictions-1.parquet").open("ab") as stream:
                stream.write(b"changed")
            with self.assertRaisesRegex(ValueError, "baseline output differs"):
                verified_baseline(copied, image)


if __name__ == "__main__":
    unittest.main()
