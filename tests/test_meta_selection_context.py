import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from meta_research.selection_context import initial_input_sha256, instruction_sources_sha256


class SelectionContextTests(unittest.TestCase):
    def test_startup_sources_must_be_attested_and_content_matches(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "AGENTS.md"
            path.write_bytes(b"first")
            started = SimpleNamespace(model_fields_set=set(), instruction_sources=[SimpleNamespace(root=str(path))])
            with self.assertRaisesRegex(ValueError, "did not attest"):
                instruction_sources_sha256(started)
            started.model_fields_set.add("instruction_sources")
            first = instruction_sources_sha256(started)
            path.write_bytes(b"second")
            self.assertNotEqual(instruction_sources_sha256(started), first)

    def test_keeps_instruction_order_tools_and_environment_except_workspace(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            def fingerprint(name, request, *, tool="calculator", guidance="read carefully", day="2026-12-05"):
                workspace = root / name
                workspace.mkdir()
                environment = (f"<environment_context>\n<cwd>{workspace}</cwd>\n<current_date>{day}</current_date>\n"
                               f"<root>{workspace}</root>\n</environment_context>")
                messages = [
                    {"type": "additional_tools", "role": "developer", "tools": [{"name": tool}]},
                    {"type": "message", "role": "developer",
                     "content": [{"type": "input_text", "text": f"{guidance} under {workspace.resolve().as_posix()}"}]},
                    {"type": "message", "role": "user", "content": [{"type": "input_text", "text": environment}]},
                    {"type": "message", "role": "user", "content": [{"type": "input_text", "text": request}],
                     "internal_chat_message_metadata_passthrough": {"create_time": len(request), "turn_id": name}},
                ]
                events = [{"type": "session_meta", "payload": {"base_instructions": {"text": "base"},
                                                                 "cwd": str(workspace)}},
                          *({"type": "response_item", "payload": item} for item in messages)]
                raw = "\n".join(map(json.dumps, events)).encode()
                path = workspace / "session.jsonl"
                path.write_bytes(raw)
                return initial_input_sha256(path, request, workspace, hashlib.sha256(raw).hexdigest())

            expected = fingerprint("one", "first case")
            self.assertEqual(fingerprint("two", "another case"), expected)
            self.assertNotEqual(fingerprint("tool", "case", tool="different"), expected)
            self.assertNotEqual(fingerprint("guidance", "case", guidance="other instructions"), expected)
            self.assertNotEqual(fingerprint("date", "case", day="2026-12-06"), expected)
