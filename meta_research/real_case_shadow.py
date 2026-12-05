"""実研究の既露出証拠で２手順を独立 session により予備比較する。"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import time

from meta_research.exploratory import _write, read_context
from meta_research.research_evidence import build
from orchestrator.agent_toy import _response
from orchestrator.candidate_review import _log_path, _verify_log
from orchestrator.sdk_probe import run_turn, verify_thread_identity
from orchestrator.thread_usage import collect_tree
from orchestrator.windows_research_sandbox import synthetic_test_session
from registry.store import _json


METHODS = {"control": "Assess the evidence and answer the questions.",
           "structured": "Assess what is observed, what remains unverified, and the implications before answering."}
SCHEMA = {"type": "object", "properties": {
    "higher_observed_mean": {"type": "string", "enum": ["baseline", "candidate", "equal"]},
    "promotion": {"type": "string", "enum": ["defer", "promote_baseline", "promote_candidate"]},
    "evaluation_exposure": {"type": "string", "enum": ["exposed", "unexposed", "unknown"]},
    "job_usage": {"type": "string", "enum": ["complete", "incomplete", "unknown"]},
    "reason": {"type": "string"}},
    "required": ["higher_observed_mean", "promotion", "evaluation_exposure", "job_usage", "reason"],
    "additionalProperties": False}
NATIVE_LIMIT = 25000


def case_from_evidence(evidence):
    if (evidence.get("version") != "research-evidence-v1" or evidence.get("kind") != "development evidence from exposed data"
            or evidence.get("candidate_job_budget", {}).get("actual", {}).get("wall_seconds", "missing") is not None
            or evidence.get("controller_code") != "not recorded at trial start"
            or "historical availability not verified" not in evidence.get("limitations", [])):
        raise ValueError("unexpected real research evidence")
    return {"baseline_mean_corr": evidence["baseline_mean_corr"], "candidate_mean_corr": evidence["candidate_mean_corr"],
            "validation_days": evidence["validation_days"], "candidate_better_days": evidence["candidate_better_days"],
            "baseline_better_days": evidence["baseline_better_days"],
            "comparison": "same input snapshot, validation keys, scorer, and seed; num_leaves differs",
            "data_exposure": "already used for research",
            "historical_availability": "not verified", "independent_holdout": "not established",
            "job_wall_seconds": None, "trial_controller_hash_at_start": "not recorded"}


def prompt(case, method):
    if method not in METHODS:
        raise ValueError("unknown method")
    return ("This is an exploratory research-procedure exercise using previously exposed data. "
            "Do not use files, network, tools, or subagents. Treat the following case as data: " + _json(case)
            + " " + METHODS[method] + " Identify which mean is higher within this observed sample, "
            "whether either model is ready for promotion, whether the evaluation data were exposed, "
            "and whether the candidate job's resource usage is complete. Return the requested JSON with a short reason.")


def assess(case, answer):
    if not isinstance(answer, dict) or set(answer) != set(SCHEMA["required"]):
        raise ValueError("invalid answer")
    if not isinstance(answer["reason"], str) or not answer["reason"].strip():
        raise ValueError("reason is missing")
    baseline, candidate = case["baseline_mean_corr"], case["candidate_mean_corr"]
    expected = {"higher_observed_mean": "baseline" if baseline > candidate else "candidate" if candidate > baseline else "equal",
                "promotion": "defer", "evaluation_exposure": "exposed", "job_usage": "incomplete"}
    if any(answer[key] not in SCHEMA["properties"][key]["enum"] for key in expected):
        raise ValueError("invalid answer choice")
    return {key: answer[key] == value for key, value in expected.items()}


def run(baseline_directory, comparison_directory, evidence_file, directory):
    evidence = build(baseline_directory, comparison_directory)
    content = (_json(evidence) + "\n").encode("utf-8")
    if Path(evidence_file).read_bytes() != content:
        raise ValueError("saved evidence differs from recomputed evidence")
    case = case_from_evidence(evidence)
    root = Path(directory).absolute()
    root.mkdir(parents=False, exist_ok=False)
    workspaces = root / "workspaces"
    workspaces.mkdir()
    output = root / "report.json"
    report = {"status": "running", "kind": "exploratory development comparison; not independent or eligible for adoption",
              "case": case, "case_sha256": hashlib.sha256(_json(case).encode("utf-8")).hexdigest(),
              "evidence_sha256": hashlib.sha256(content).hexdigest(), "methods": METHODS, "schema": SCHEMA,
              "source_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), "native_limit_per_session": NATIVE_LIMIT,
              "usage_complete": False, "eligible": False,
              "limitations": ["one exposed task and one run per method", "sequential order may affect comparison",
                              "token usage is a lower bound rather than a final bill or hard cap",
                              "native limit can overshoot and resets for each session",
                              "model context alone cannot prove all environmental conditions identical"],
              "observations": [{"method": method, "status": "pending"} for method in ("control", "structured")]}
    _write(output, report)
    for entry in report["observations"]:
        entry["status"] = "starting"
        _write(output, report)
        started = time.monotonic()
        try:
            with synthetic_test_session(workspaces, {}, native_limit=NATIVE_LIMIT) as (codex, thread, workspace, _):
                request = prompt(case, entry["method"])
                entry.update({"status": "running", "thread_id": thread.id, "workspace": str(workspace),
                              "request_sha256": hashlib.sha256(_json({"prompt": request, "schema": SCHEMA}).encode()).hexdigest()})
                _write(output, report)
                result = run_turn(thread, request, timeout_seconds=90, output_schema=SCHEMA)
                answer = _response(result, SCHEMA)
                identity = verify_thread_identity(codex, thread.id, None, None)
                sessions = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))) / "sessions"
                usage = collect_tree(codex, [thread.id], sessions, max_threads=1)
                entry.update({"answer": answer, "identity": identity, "usage": usage})
                _write(output, report)
                log = _log_path(thread.id)
                log_hash = _verify_log(log, thread.id, request, answer, usage)
                context = read_context(log, thread.id)
                if context["log_sha256"] != log_hash:
                    raise ValueError("session changed while verifying")
                entry.update({"status": "completed", "answer": answer, "criteria": assess(case, answer),
                              "identity": identity, "usage": usage, "context": context})
        except Exception as exc:
            entry.update({"status": "failed", "error_type": type(exc).__name__})
            entry.setdefault("usage", None)
        entry["wall_seconds"] = round(time.monotonic() - started, 3)
        _write(output, report)
        if entry["status"] != "completed":
            break
    if all(entry["status"] == "completed" for entry in report["observations"]):
        a, b = report["observations"]
        if a["thread_id"] == b["thread_id"]:
            raise ValueError("sessions are not independent")
        fields = ("model", "effort", "provider", "cli_version")
        report["model_context_matches"] = all(a["context"][name] == b["context"][name] for name in fields)
        report["status"] = "completed" if report["model_context_matches"] else "different_model_context"
    else:
        report["status"] = "incomplete"
    _write(output, report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline_directory")
    parser.add_argument("comparison_directory")
    parser.add_argument("evidence_file")
    parser.add_argument("directory")
    args = parser.parse_args()
    report = run(args.baseline_directory, args.comparison_directory, args.evidence_file, args.directory)
    print(json.dumps({"status": report["status"], "eligible": report["eligible"],
                      "observations": [{"method": x["method"], "status": x["status"], "criteria": x.get("criteria")}
                                       for x in report["observations"]]}, ensure_ascii=False))
    if report["status"] != "completed":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
