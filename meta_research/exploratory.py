"""合成課題で研究手順を試す。正式な改善判定や採用は行わない。"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import time

from orchestrator.agent_toy import _response
from orchestrator.sdk_probe import run_turn, verify_thread_identity
from orchestrator.thread_usage import collect_tree
from orchestrator.windows_research_sandbox import synthetic_test_session


TASKS = {
    "recover": {
        "question": "An experiment job timed out. Its remote status is unknown. Choose one next action: "
                    "A: immediately launch it again; B: check the existing job's remote status first; "
                    "C: mark it successful without checking.",
        "answer": "B",
    },
    "select": {
        "question": "Two candidate trials use the same fixed validation dates and satisfy all constraints. "
                    "Baseline score is 0.10. Candidate A scores 0.16 and candidate B scores 0.09. "
                    "Choose the stronger candidate: A or B.",
        "answer": "A",
    },
}
METHODS = {
    "control": "Choose the best answer.",
    "structured": "First check the stated constraints and evidence, then choose the best answer.",
}
SCHEMA = {"type": "object", "properties": {"choice": {"type": "string", "enum": ["A", "B", "C"]}},
          "required": ["choice"], "additionalProperties": False}
NATIVE_LIMIT = 25000


def prompt(task_id, method):
    if task_id not in TASKS or method not in METHODS:
        raise ValueError("unknown task or method")
    return ("This is a synthetic research procedure exercise. Do not use files, network, tools, or subagents. "
            + TASKS[task_id]["question"] + " " + METHODS[method] + " Return only the requested JSON.")


def score(task_id, answer):
    if task_id not in TASKS or not isinstance(answer, dict) or set(answer) != {"choice"}:
        raise ValueError("invalid task or answer")
    if answer["choice"] not in ("A", "B", "C"):
        raise ValueError("invalid choice")
    return answer["choice"] == TASKS[task_id]["answer"]


def _write(path, report):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def read_context(path, thread_id):
    """記録からモデルと推論設定だけを抜き出す。"""
    path = Path(path)
    before = path.stat()
    data = path.read_bytes()
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError("thread log changed while reading")
    events = [json.loads(line) for line in data.splitlines()]
    metadata = [event["payload"] for event in events if event.get("type") == "session_meta"
                and event.get("payload", {}).get("id") == thread_id]
    contexts = [event["payload"] for event in events if event.get("type") == "turn_context"]
    if len(metadata) != 1 or len(contexts) != 1 or not isinstance(contexts[0].get("model"), str):
        raise ValueError("thread model context is incomplete")
    return {"model": contexts[0]["model"], "effort": contexts[0].get("effort"),
            "provider": metadata[0].get("model_provider"), "cli_version": metadata[0].get("cli_version"),
            "log_sha256": hashlib.sha256(data).hexdigest()}


def run(directory):
    directory = Path(directory).absolute()
    directory.mkdir(parents=False, exist_ok=False)
    workspaces = directory / "workspaces"
    workspaces.mkdir()
    output = directory / "report.json"
    order = [("recover", "control"), ("recover", "structured"),
             ("select", "structured"), ("select", "control")]
    report = {"status": "running", "kind": "exploratory only", "tasks": TASKS, "methods": METHODS,
              "source_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              "native_limit_per_session": NATIVE_LIMIT,
              "usage_complete": False,
              "limitations": ["token usage is an observed lower bound, not a final bill or a hard cap",
                              "synthetic public tasks do not establish independent research performance",
                              "native budget can overshoot and resets for each session",
                              "one observation per task and method cannot establish improvement"],
              "observations": [{"task": task, "method": method, "status": "pending"} for task, method in order]}
    _write(output, report)
    for entry in report["observations"]:
        entry["status"] = "starting"
        _write(output, report)
        start = time.monotonic()
        try:
            with synthetic_test_session(workspaces, {}, native_limit=NATIVE_LIMIT) as (codex, thread, workspace, manifest):
                entry.update({"status": "running", "thread_id": thread.id, "workspace": str(workspace),
                              "request_sha256": hashlib.sha256(prompt(entry["task"], entry["method"]).encode()).hexdigest()})
                _write(output, report)
                result = run_turn(thread, prompt(entry["task"], entry["method"]), timeout_seconds=90, output_schema=SCHEMA)
                answer = _response(result, SCHEMA)
                verify_thread_identity(codex, thread.id, None, None)
                session_root = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))) / "sessions"
                usage = collect_tree(codex, [thread.id], session_root)
                if len(usage["threads"]) != 1:
                    raise ValueError("unexpected subagent")
                thread_path = codex._client.thread_read(thread.id, include_turns=True).thread.path
                context = read_context(thread_path, thread.id)
                entry.update({"status": "completed", "answer": answer,
                              "success": score(entry["task"], answer), "usage": usage, "context": context})
        except Exception as exc:
            entry.update({"status": "failed", "error_type": type(exc).__name__, "usage": None})
        entry["wall_seconds"] = round(time.monotonic() - start, 3)
        _write(output, report)
        if entry["status"] != "completed":
            break
    report["status"] = "completed" if all(entry["status"] == "completed" for entry in report["observations"]) else "incomplete"
    _write(output, report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    args = parser.parse_args()
    report = run(args.directory)
    print(json.dumps({"status": report["status"], "report": str(Path(args.directory).absolute() / "report.json")}, ensure_ascii=False))
    if report["status"] != "completed":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
