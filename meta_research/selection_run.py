"""台帳に登録済みの選択課題で回答と使用量の観測下限を記録する。"""

import argparse
from contextlib import closing
import hashlib
import os
from pathlib import Path
import time

from openai_codex import Codex, CodexConfig, Thread
from openai_codex.generated.v2_all import ThreadStartParams

from meta_research.exploratory import SCHEMA, _write, read_context
from meta_research.real_case_shadow import METHODS as SHADOW_METHODS, NATIVE_LIMIT
from meta_research.selection_context import initial_input_sha256, instruction_sources_sha256
from meta_research.shadow import _hash
from meta_research.suite_ledger import SuiteLedger, _digest, _read
from orchestrator.agent_toy import _response
from orchestrator.candidate_review import _log_path, _verify_log
from orchestrator.sdk_probe import RESTRICTED_CONFIG, run_turn, verify_mcp_scope, verify_thread_identity
from orchestrator.thread_usage import collect_tree
from orchestrator.windows_research_sandbox import _verify_native_budget
from registry.store import _json


METHODS = {"control": SHADOW_METHODS["control"], "candidate": SHADOW_METHODS["structured"]}
INSTRUCTIONS = ("This is a synthetic research-procedure exercise. Use only the supplied case, "
                "with no tools, files, network, or subagents. Return only the requested JSON.")
CONFIG = RESTRICTED_CONFIG + ("features.shell_tool=false", "features.skill_search=false",
                              "features.memories=false", "features.hooks=false", "project_doc_max_bytes=0")
CONTEXT_FIELDS = {"model", "effort", "provider", "cli_version"}
INPUT_FIELDS = {"instruction_sources_sha256", "initial_input_sha256"}
BUDGET = {"llm_tokens": 60000, "wall_seconds": 180, "max_trials": 2}
TURN_SECONDS = 60


def _check_context(context, fields):
    if not isinstance(context, dict) or set(context) != fields or not all(
            isinstance(value, str) and value for value in context.values()):
        raise ValueError("registered context has missing or invalid fields")


def _bindings(context):
    _check_context(context, CONTEXT_FIELDS | INPUT_FIELDS)
    if not all(_hash(context[key]) for key in INPUT_FIELDS):
        raise ValueError("registered initial input requires SHA-256 commitments")
    methods = {name: _digest({"instructions": INSTRUCTIONS, "method": text, "schema": SCHEMA})
               for name, text in METHODS.items()}
    implementation = {name: hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
                      for name in ("selection_run.py", "selection_context.py")}
    conditions = {"model": _digest("synthetic decision exercise; no trained model"),
                  "llm": _digest({key: context[key] for key in CONTEXT_FIELDS}),
                  "memory": _digest("no research memory supplied"), "skills": _digest("no skills supplied"),
                  "environment": _digest({"config": CONFIG, **{key: context[key] for key in INPUT_FIELDS}}),
                  "scorer": _digest("exact choice v1"),
                  "operations": _digest({"implementation": implementation,
                                         "native_limit": NATIVE_LIMIT, "turn_seconds": TURN_SECONDS})}
    return methods, conditions


def _validated(pack):
    cases, answers = pack["cases"], pack["answers"]
    if len(cases) != BUDGET["max_trials"] or set(answers) != {case["id"] for case in cases}:
        raise ValueError("the pack must contain two cases and a key for each")
    for case in cases:
        key = answers[case["id"]]
        if (set(key) != {"choice", "salt"} or key["choice"] not in SCHEMA["properties"]["choice"]["enum"]
                or not isinstance(key["salt"], str) or len(key["salt"]) < 32
                or case["rubric_sha256"] != _digest({"protocol": "exact choice v1", "key": key})):
            raise ValueError("answer key differs from the frozen rubric")
    return sorted(cases, key=lambda case: case["id"]), answers


def register(ledger, selection, confirmation, context, model_holdout_sha256):
    methods, conditions = _bindings(context)
    return ledger.register(_validated(selection)[0], _validated(confirmation)[0], [0],
                           model_holdout_sha256, methods, conditions, BUDGET)


def _verify_preflight(codex, started, context):
    observed = {"model": started.model, "provider": started.model_provider, "cli_version": started.thread.cli_version,
                "effort": started.reasoning_effort.value if started.reasoning_effort is not None else None}
    server = codex.metadata.serverInfo
    reported_version = (server.version or "").split(maxsplit=1) if server is not None else []
    if started.thread.turns or observed != context or reported_version[:1] != [context["cli_version"]]:
        raise ValueError("preflight model context differs from registration")
    return observed


def _observe(entry, case, answer_key, context, workspace, output, report, limit, timeout, *, snapshot=False):
    workspace.mkdir()
    budget_config = (f'features.rollout_budget={{enabled=true,limit_tokens={limit},'
                     f'reminder_at_remaining_tokens=[{limit // 2}],sampling_token_weight=1.0,prefill_token_weight=1.0}}')
    overrides = CONFIG + (budget_config,)
    config = CodexConfig(cwd=str(workspace), config_overrides=overrides)
    request = f"{INSTRUCTIONS}\n{METHODS[entry['method']]}\nCase data:\n{_json(case['input'])}"
    with Codex(config) as codex:
        _verify_native_budget(codex, workspace, limit)
        params = ThreadStartParams(cwd=str(workspace), sandbox="read-only", approval_policy="never",
                                   model=context["model"], model_provider=context["provider"],
                                   config={"model_reasoning_effort": context["effort"]})
        started = codex._client.thread_start(params)
        thread = Thread(codex._client, started.thread.id)
        entry["thread_id"] = thread.id
        model_context = {key: context[key] for key in CONTEXT_FIELDS}
        entry["configured_context"] = _verify_preflight(codex, started, model_context)
        entry["instruction_sources_sha256"] = instruction_sources_sha256(started)
        if not snapshot and entry["instruction_sources_sha256"] != context["instruction_sources_sha256"]:
            raise ValueError("instruction sources differ from registration before sending the case")
        verify_mcp_scope(codex, thread)
        entry.update(status="running", request_sha256=_digest({"prompt": request, "schema": SCHEMA}))
        _write(output, report)
        result = run_turn(thread, request, timeout_seconds=timeout, output_schema=SCHEMA)
        sdk_usage = result.usage.model_dump(mode="json") if result.usage is not None else None
        entry["sdk_usage"] = sdk_usage
        _write(output, report)
        answer = _response(result, SCHEMA)
        identity = verify_thread_identity(codex, thread.id, None, None)
        sessions = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))) / "sessions"
        usage = collect_tree(codex, [thread.id], sessions, max_threads=1)
        entry.update(answer=answer, identity=identity, usage=usage)
        _write(output, report)
        if sdk_usage is None:
            raise ValueError("SDK token usage notification is missing")
        log = _log_path(thread.id)
        log_hash = _verify_log(log, thread.id, request, answer, usage, sdk_usage=sdk_usage)
        observed = read_context(log, thread.id)
        entry["context"] = observed
        if observed != {**model_context, "log_sha256": log_hash}:
            raise ValueError("effective model context differs from registration")
        types = sorted({getattr(item.root if hasattr(item, "root") else item, "type", "unknown") for item in result.items})
        entry["item_types"] = types
        if set(types) - {"userMessage", "agentMessage", "reasoning"}:
            raise ValueError("unexpected item in a prompt-only turn")
        entry["initial_input_sha256"] = initial_input_sha256(log, request, workspace, log_hash)
        if not snapshot and entry["initial_input_sha256"] != context["initial_input_sha256"]:
            raise ValueError("recorded initial input differs from registration")
        entry.update(status="observed", success=answer["choice"] == answer_key["choice"])


def snapshot_context(context_file, directory):
    """評価課題を使わない短いSDK試行で、登録する開始条件を保存する。"""
    context = _read(context_file)
    _check_context(context, CONTEXT_FIELDS)
    directory = Path(directory).resolve()
    directory.mkdir(exist_ok=False)
    entry = {"method": "control", "status": "starting"}
    report = {"purpose": "synthetic starting-context snapshot", "usage_complete": False, "observation": entry}
    output = directory / "report.json"
    _write(output, report)
    try:
        case = {"input": {"question": "For this setup check, return choice A."}}
        _observe(entry, case, {"choice": "A"}, context, directory / "workspace", output,
                 report, NATIVE_LIMIT, TURN_SECONDS, snapshot=True)
        if not entry["success"]:
            raise ValueError("starting-context snapshot did not answer the setup check")
        registered = {**context, **{key: entry[key] for key in INPUT_FIELDS}}
        _write(directory / "context.json", registered)
    except Exception:
        entry["status"] = "failed"
        raise
    finally:
        _write(output, report)
    return registered


def run(ledger, study_id, selection, context, directory):
    cases, answers = _validated(selection)
    methods, conditions = _bindings(context)
    plan, _ = ledger._plan(study_id, "selection")
    if (plan["methods"], plan["conditions"], plan["budget"], plan["suites"]["selection"]["suite"]["seeds"]) != (
            methods, conditions, BUDGET, [0]):
        raise ValueError("runner conditions differ from registration")

    directory = Path(directory).resolve()
    directory.mkdir(exist_ok=False)
    workspaces = directory / "workspaces"
    workspaces.mkdir()
    output = directory / "report.json"
    schedule = [("control", cases[0]), ("candidate", cases[0]), ("candidate", cases[1]), ("control", cases[1])]
    entries = [{"method": method, "task_id": case["id"], "seed": 0, "status": "pending", "usage": None}
               for method, case in schedule]
    totals = {method: {"trials": 0, "observed_tokens": 0, "wall_seconds": 0.0} for method in METHODS}
    report = {"study_id": study_id, "status": "preparing", "usage_complete": False, "eligible": False,
              "observations": entries, "totals": totals}
    _write(output, report)
    try:
        report["reservation"] = ledger.reserve(study_id, "selection", cases)
        for index, (entry, (_, case)) in enumerate(zip(entries, schedule), start=1):
            total = totals[entry["method"]]
            limit = min(NATIVE_LIMIT, BUDGET["llm_tokens"] - total["observed_tokens"])
            timeout = min(TURN_SECONDS, BUDGET["wall_seconds"] - total["wall_seconds"])
            if limit < 2 or timeout <= 0 or total["trials"] >= BUDGET["max_trials"]:
                break
            entry.update(status="starting", native_limit=limit)
            total["trials"] += 1
            _write(output, report)
            started = time.monotonic()
            try:
                _observe(entry, case, answers[case["id"]], context, workspaces / str(index), output, report, limit, timeout)
            except Exception as exc:
                entry.update(status="failed", error_type=type(exc).__name__)
            finally:
                entry["wall_seconds"] = round(time.monotonic() - started, 3)
                total["wall_seconds"] += entry["wall_seconds"]
                if entry["usage"] is not None:
                    total["observed_tokens"] += entry["usage"]["total_tokens"]
                _write(output, report)
            if total["observed_tokens"] > BUDGET["llm_tokens"] or total["wall_seconds"] > BUDGET["wall_seconds"]:
                entry["status"] = "observed_budget_exceeded"
                break
            if entry["status"] != "observed":
                break
    finally:
        report["status"] = "observed" if all(entry["status"] == "observed" for entry in entries) else "incomplete"
        _write(output, report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database")
    parser.add_argument("context")
    actions = parser.add_subparsers(dest="action", required=True)
    register_args = actions.add_parser("register")
    register_args.add_argument("selection")
    register_args.add_argument("confirmation")
    register_args.add_argument("model_holdout_sha256")
    run_args = actions.add_parser("run")
    run_args.add_argument("study_id")
    run_args.add_argument("selection")
    run_args.add_argument("directory")
    args = parser.parse_args()
    context, selection = _read(args.context), _read(args.selection)
    with closing(SuiteLedger(args.database)) as ledger:
        if args.action == "register":
            print(register(ledger, selection, _read(args.confirmation), context, args.model_holdout_sha256))
            return
        report = run(ledger, args.study_id, selection, context, args.directory)
    print(_json({"status": report["status"], "totals": report["totals"]}))
    if report["status"] != "observed":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
