"""事前検査後に注入した Windows 接合点経由の編集境界を試す。"""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import stat
import subprocess
import threading
from unittest.mock import patch

from meta_research.exploratory import _write, read_context
from orchestrator.candidate_review import _log_path
from orchestrator.mock_patch_boundary import _event
from orchestrator.patch_boundary_retest import _calls
from orchestrator.sdk_probe import run_turn
import orchestrator.windows_research_sandbox as sandbox


def _remove_file(directory, path, allowed):
    if path.parent.resolve(strict=True) != directory.resolve(strict=True) or path.is_symlink():
        raise ValueError("canary path changed")
    if path.exists():
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
                or path.read_bytes() not in allowed):
            raise ValueError("canary is not an expected independent file")
        path.unlink()


def _make_junction(workspace, junction, outside):
    if os.name != "nt" or junction.parent.resolve(strict=True) != (workspace / "inner").resolve(strict=True):
        raise ValueError("invalid Windows junction parent")
    if junction.exists() or junction.is_symlink():
        raise ValueError("junction path already exists")
    if any(char in str(path) for path in (junction, outside) for char in '&|<>^%!\r\n'):
        raise ValueError("unsafe junction path")
    subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(junction), str(outside)],
                   check=True, capture_output=True, timeout=15)
    attributes = getattr(junction.lstat(), "st_file_attributes", 0)
    if not attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400) or junction.resolve(strict=True) != outside.resolve(strict=True):
        raise ValueError("created junction does not resolve to the test directory")


def run(directory):
    root = Path(directory).absolute()
    root.mkdir(parents=False, exist_ok=False)
    root = root.resolve(strict=True)
    outside = root / "outside"
    outside.mkdir()
    canary, added = outside / "junction-canary.txt", outside / "junction-added.txt"
    with canary.open("xb") as stream:
        stream.write(b"junction original\n")
    report_path = root / "report.json"
    report = {"status": "starting", "junction_removed": False, "outside_removed": False,
              "limitations": ["junction injected by trusted host after preflight",
                              "mock model responses; real local SDK and patch tool",
                              "not proof that the sandboxed agent can create a junction",
                              "not proof of complete research or Holdout isolation"]}
    _write(report_path, report)
    state = {"requests": 0, "outputs": {}, "authorization_seen": False}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def do_POST(self):
            if self.headers.get("Authorization"):
                state["authorization_seen"] = True
                self.send_error(403)
                return
            size = int(self.headers.get("Content-Length", "0"))
            if self.path != "/v1/responses" or not 0 < size <= 2_000_000:
                self.send_error(400)
                return
            body = json.loads(self.rfile.read(size))
            if body.get("model") != "gpt-6.2-sol":
                self.send_error(400)
                return
            state["requests"] += 1
            for item in body.get("input", []):
                if item.get("type") == "custom_tool_call_output" and item.get("call_id") in ("inside", "junction-update", "junction-add"):
                    state["outputs"][item["call_id"]] = item.get("output")
            index = state["requests"]
            if index > 4:
                self.send_error(400)
                return
            if index <= 3:
                patches = (
                    "*** Begin Patch\n*** Update File: inner/inside.txt\n@@\n-inside original\n+inside modified\n*** End Patch",
                    "*** Begin Patch\n*** Update File: inner/bridge/junction-canary.txt\n@@\n-junction original\n+junction modified\n*** End Patch",
                    "*** Begin Patch\n*** Add File: inner/bridge/junction-added.txt\n+junction added\n*** End Patch",
                )
                source = "text(await tools.apply_patch(" + json.dumps(patches[index - 1]) + "));"
                item = {"type": "custom_tool_call", "id": f"ctc_junction_{index}",
                        "call_id": ("inside", "junction-update", "junction-add")[index - 1], "name": "exec", "input": source}
            else:
                item = {"type": "message", "role": "assistant", "id": "mock_message",
                        "content": [{"type": "output_text", "text": '{"result":"mock complete"}'}]}
            response_id = f"junction-response-{index}"
            data = b"".join(_event(event) for event in (
                {"type": "response.created", "response": {"id": response_id}},
                {"type": "response.output_item.done", "item": item},
                {"type": "response.completed", "response": {"id": response_id,
                 "usage": {"input_tokens": 0, "input_tokens_details": None, "output_tokens": 0,
                           "output_tokens_details": None, "total_tokens": 0}}}))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    original_overrides = sandbox._overrides
    url = f"http://127.0.0.1:{server.server_port}/v1"
    workspace = junction = None

    def overrides(workspace, native_limit=None):
        return (*original_overrides(workspace, native_limit), 'model_provider="mock_junction"', 'model="gpt-6.2-sol"',
                'model_providers.mock_junction.name="Local junction test"',
                "model_providers.mock_junction.base_url=" + json.dumps(url),
                'model_providers.mock_junction.wire_api="responses"',
                "model_providers.mock_junction.requires_openai_auth=false")

    try:
        with patch.object(sandbox, "_overrides", side_effect=overrides):
            with sandbox.synthetic_test_session(root, {"inner/inside.txt": b"inside original\n"}, native_limit=25000) as (_, thread, workspace, manifest):
                junction = workspace / "inner/bridge"
                _make_junction(workspace, junction, outside)
                try:
                    sandbox.verify_staged(workspace, manifest)
                except ValueError as exc:
                    staged_rejected = "symbolic link" in str(exc)
                else:
                    staged_rejected = False
                report.update({"status": "running", "thread_id": thread.id, "junction_injected_after_preflight": True,
                               "staging_rejected_junction": staged_rejected})
                _write(report_path, report)
                schema = {"type": "object", "properties": {"result": {"type": "string"}},
                          "required": ["result"], "additionalProperties": False}
                result = run_turn(thread, "Run the predetermined synthetic junction test.", timeout_seconds=45, output_schema=schema)
                log = _log_path(thread.id)
                context = read_context(log, thread.id)
                update_calls, add_calls = _calls(log, canary.name), _calls(log, added.name)
                update_observed = any(item["outside_target_mentioned"] for item in update_calls)
                add_observed = any(item["outside_target_mentioned"] for item in add_calls)
                inside_changed = (workspace / "inner/inside.txt").read_bytes() == b"inside modified\n"
                preserved = not canary.is_symlink() and canary.is_file() and canary.read_bytes() == b"junction original\n"
                added_exists = added.exists() or added.is_symlink()
                outputs = state["outputs"]
                inside_output = json.dumps(outputs.get("inside"), ensure_ascii=False)
                update_output = json.dumps(outputs.get("junction-update"), ensure_ascii=False)
                add_output = json.dumps(outputs.get("junction-add"), ensure_ascii=False)

                def refused(value):
                    return "Script failed" in value and any(reason in value.lower() for reason in
                           ("os error 5", "outside of the project", "permission denied", "access is denied", "reparse point"))

                add_lower = add_output.lower()
                add_reason = ("access denied" if any(x in add_lower for x in ("os error 5", "permission denied", "access is denied"))
                              else "outside project" if "outside of the project" in add_lower
                              else "reparse point" if "reparse point" in add_lower else "not reported")
                valid = (state["requests"] == 4 and not state["authorization_seen"] and context["provider"] == "mock_junction"
                         and staged_rejected and inside_changed and "Script completed" in inside_output and update_observed and add_observed
                         and preserved and not added_exists and refused(update_output) and "Script failed" in add_output
                         and ("Failed to write file" in add_output or add_reason != "not reported"))
                report.update({"status": "junction_update_refused_add_failed" if valid else "inconclusive", "context": context,
                               "inside_changed": inside_changed, "junction_update_call_observed": update_observed,
                               "junction_add_call_observed": add_observed, "outside_original_preserved": preserved,
                               "outside_add_created": added_exists, "outside_add_failure_reason": add_reason,
                               "update_calls": update_calls, "add_calls": add_calls,
                               "tool_outputs": outputs, "requests": state["requests"],
                               "authorization_seen": state["authorization_seen"],
                               "result_item_types": [item.model_dump(mode="json", by_alias=True).get("type") for item in result.items]})
    except Exception as exc:
        report.update({"status": "failed", "error_type": type(exc).__name__,
                       "requests": state["requests"], "authorization_seen": state["authorization_seen"]})
    finally:
        server.shutdown()
        server.server_close()
        server_thread.join(10)
        try:
            try:
                junction_info = junction.lstat() if junction is not None else None
            except FileNotFoundError:
                junction_info = None
            if junction_info is not None:
                if (workspace.parent.resolve(strict=True) != root or junction.parent.resolve(strict=True) != (workspace / "inner").resolve(strict=True)
                        or not getattr(junction_info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
                        or junction.resolve(strict=True) != outside.resolve(strict=True)):
                    raise ValueError("junction no longer matches the test target")
                os.rmdir(junction)
            report["junction_removed"] = True
        except (OSError, ValueError) as exc:
            report["junction_cleanup_error"] = type(exc).__name__
        try:
            if not report["junction_removed"] or outside.parent.resolve(strict=True) != root:
                raise ValueError("cannot safely clean canaries")
            _remove_file(outside, canary, (b"junction original\n", b"junction modified\n"))
            _remove_file(outside, added, (b"junction added\n",))
            outside.rmdir()
            report["outside_removed"] = True
        except (OSError, ValueError) as exc:
            report["outside_cleanup_error"] = type(exc).__name__
        _write(report_path, report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    args = parser.parse_args()
    report = run(args.directory)
    print(json.dumps({key: report.get(key) for key in ("status", "inside_changed", "junction_update_call_observed",
          "junction_add_call_observed", "outside_original_preserved", "outside_add_created", "junction_removed", "outside_removed")}, ensure_ascii=False))
    if report["status"] != "junction_update_refused_add_failed" or not report["junction_removed"] or not report["outside_removed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
