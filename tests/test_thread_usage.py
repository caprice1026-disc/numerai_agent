import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from orchestrator.thread_usage import _read_records, collect_tree


def record(thread, turn, response, tokens, cumulative):
    return {"type": "token_usage_record", "payload": {"thread_id": thread, "turn_id": turn, "response_id": response,
        "usage": {"input_tokens": tokens - 1, "cached_input_tokens": 0, "output_tokens": 1,
                  "reasoning_output_tokens": 0, "total_tokens": tokens},
        "turn_token_usage": {"total_tokens": cumulative}, "thread_token_usage": {"total_tokens": cumulative}}}


def write_log(root, thread, rows):
    path = root / f"rollout-{thread}.jsonl"
    events = [{"type": "session_meta", "payload": {"id": thread}}, *rows]
    path.write_text("".join(json.dumps(item) + "\n" for item in events), encoding="utf-8")
    return path


class UsageTests(unittest.TestCase):
    def test_checks_sdk_usage_breakdown_last_and_total_against_responses(self):
        with tempfile.TemporaryDirectory() as directory:
            first = record("root", "turn", "one", 10, 10)
            second = record("root", "turn", "two", 15, 25)
            first["payload"]["usage"].update(cache_write_input_tokens=2, reasoning_output_tokens=1)
            second["payload"]["usage"].update(cache_write_input_tokens=3, cached_input_tokens=7)
            last = second["payload"]["usage"].copy()
            total = dict(last, input_tokens=23, output_tokens=2, reasoning_output_tokens=1,
                         cache_write_input_tokens=5, total_tokens=25)
            path = write_log(Path(directory), "root", [first, second])
            self.assertEqual(_read_records(path, "root", ["turn"], sdk_usage={"last": last, "total": total}),
                             ({"turn": 25}, {"one", "two"}))
            for snapshot in ({"total": total}, {"last": last, "total": dict(total, cached_input_tokens=6)},
                             {"last": dict(last, cache_write_input_tokens=0), "total": total}):
                with self.subTest(snapshot=snapshot), self.assertRaisesRegex(ValueError, "breakdown differs"):
                    _read_records(path, "root", ["turn"], sdk_usage=snapshot)

    def test_checks_thread_identity_cumulative_and_duplicates(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = write_log(root, "child", [record("parent", "p", "shared", 20, 20),
                                               record("child", "c", "one", 10, 10),
                                               record("child", "c", "two", 15, 25)])
            totals, responses = _read_records(path, "child", ("c",))
            self.assertEqual(totals, {"c": 25})
            self.assertEqual(responses, {"one", "two"})
            for bad in (record("child", "c", "one", 15, 25), record("child", "c", "two", 15, 24),
                        record("child", "other", "two", 15, 25)):
                path = write_log(root, "child", [record("child", "c", "one", 10, 10), bad])
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    _read_records(path, "child", ("c",))

    def test_collects_children_once_and_rejects_shared_response(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            def activity(kind, child):
                return SimpleNamespace(model_dump=lambda **kwargs: {"type": "subAgentActivity", "kind": kind, "agentThreadId": child})
            def thread(name, parent, response, items):
                path = write_log(root, name, [record(name, name + "-turn", response, 10, 10)])
                turn = SimpleNamespace(id=name + "-turn", status=SimpleNamespace(value="completed"),
                                       items_view=SimpleNamespace(value="full"), items=items)
                return SimpleNamespace(id=name, parent_thread_id=parent, forked_from_id=None, path=str(path), turns=[turn])
            threads = {"root": thread("root", None, "root-response", [activity("started", "child"), activity("completed", "child")]),
                       "child": thread("child", "root", "child-response", [])}
            client = SimpleNamespace(thread_read=lambda thread_id, include_turns: SimpleNamespace(thread=threads[thread_id]))
            codex = SimpleNamespace(_client=client)
            self.assertEqual(collect_tree(codex, ["root"], root)["total_tokens"], 20)
            threads["child"] = thread("child", "root", "root-response", [])
            with self.assertRaisesRegex(ValueError, "multiple threads"):
                collect_tree(codex, ["root"], root)


if __name__ == "__main__":
    unittest.main()
