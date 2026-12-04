from pathlib import Path
import tempfile
import unittest

from meta_research.exploratory import METHODS, TASKS, prompt, read_context, run, score


class MetaExploratoryTests(unittest.TestCase):
    def test_methods_receive_same_task_and_scoring_is_external(self):
        for task_id, task in TASKS.items():
            for method in METHODS:
                self.assertIn(task["question"], prompt(task_id, method))
                self.assertTrue(score(task_id, {"choice": task["answer"]}))
                self.assertFalse(score(task_id, {"choice": "C"}))
        with self.assertRaises(ValueError):
            score("recover", {"choice": "Z"})

    def test_existing_directory_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "marker"
            marker.write_text("keep", encoding="utf-8")
            with self.assertRaises(FileExistsError):
                run(directory)
            self.assertEqual(marker.read_text(encoding="utf-8"), "keep")

    def test_model_context_must_match_thread(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "thread.jsonl"
            path.write_text('{"type":"session_meta","payload":{"id":"a","model_provider":"openai"}}\n'
                            '{"type":"turn_context","payload":{"model":"model-x","effort":"low"}}\n', encoding="utf-8")
            self.assertEqual(read_context(path, "a")["model"], "model-x")
            with self.assertRaisesRegex(ValueError, "incomplete"):
                read_context(path, "b")


if __name__ == "__main__":
    unittest.main()
