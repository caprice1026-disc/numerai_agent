"""台帳に登録済みの選択課題で回答と使用量の観測下限を記録する。"""

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sys
import time

from openai_codex import Codex, CodexConfig, Thread
from openai_codex.generated.v2_all import ThreadStartParams

from meta_research.exploratory import SCHEMA, _write, read_context
from meta_research.real_case_shadow import METHODS as SHADOW_METHODS, NATIVE_LIMIT
from meta_research.response_meter import GenerationSlot, LOCAL_PROVIDER, OpenAIResponses, ResponseMeter, metered_endpoint
from meta_research.response_meter import provider_environment, provider_overrides
from meta_research.selection_context import initial_input_sha256, instruction_sources_sha256
from meta_research.shadow import _hash
from meta_research.suite_ledger import SuiteLedger, _digest, _read
from orchestrator.agent_toy import _response
from orchestrator.budget import Budget
from orchestrator.candidate_review import _log_path, _verify_log
from orchestrator.sdk_probe import RESTRICTED_CONFIG, run_turn, verify_mcp_scope, verify_thread_identity
from orchestrator.thread_usage import collect_tree
from orchestrator.windows_research_sandbox import _verify_native_budget
from orchestrator.worker_deadline import run_deadlined
from registry.store import Registry, _json


METHODS = {"control": SHADOW_METHODS["control"], "candidate": SHADOW_METHODS["structured"]}
INSTRUCTIONS = ("This is a synthetic research-procedure exercise. Use only the supplied case, "
                "with no tools, files, network, or subagents. Return only the requested JSON.")
CONFIG = RESTRICTED_CONFIG + ("features.shell_tool=false", "features.skill_search=false",
                              "features.memories=false", "features.hooks=false", "project_doc_max_bytes=0")
CONTEXT_FIELDS = {"model", "effort", "provider", "cli_version"}
INPUT_FIELDS = {"instruction_sources_sha256", "initial_input_sha256"}
METER_OUTPUT_LIMIT = 2048
BUDGET = {"llm_tokens": 60000, "wall_seconds": 180, "max_trials": 2}
TURN_SECONDS = 60
INTERRUPT_MARGIN = 2
WORKER = """import sys
if sys.stdin.buffer.read(1) != b'1':
    raise SystemExit(1)
import site
sys.executable = sys.argv[1]
site.main()
from meta_research.selection_run import _worker
_worker(sys.argv[2])
"""


def _check_context(context, fields):
    if isinstance(context, dict) and context.get("provider") == LOCAL_PROVIDER:
        fields = fields | {"meter_backend"}
        if context.get("meter_backend") not in {"openai", "fixture"}:
            raise ValueError("metered context requires a fixed backend")
    if not isinstance(context, dict) or set(context) != fields or not all(
            isinstance(value, str) and value for value in context.values()):
        raise ValueError("registered context has missing or invalid fields")


def _bindings(context):
    _check_context(context, CONTEXT_FIELDS | INPUT_FIELDS)
    if not all(_hash(context[key]) for key in INPUT_FIELDS):
        raise ValueError("registered initial input requires SHA-256 commitments")
    methods = {name: _digest({"instructions": INSTRUCTIONS, "method": text, "schema": SCHEMA})
               for name, text in METHODS.items()}
    root = Path(__file__).resolve().parents[1]
    implementation = {name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in (
        "meta_research/selection_run.py", "meta_research/selection_context.py", "meta_research/response_meter.py",
        "orchestrator/worker_deadline.py")}
    environment = {"config": CONFIG, **{key: context[key] for key in INPUT_FIELDS}}
    if context.get("provider") == LOCAL_PROVIDER:
        environment.update(meter_backend=context["meter_backend"], output_limit=METER_OUTPUT_LIMIT,
                           provider=provider_overrides(CONFIG, context["model"], "http://127.0.0.1:0/v1"))
    conditions = {"model": _digest("synthetic decision exercise; no trained model"),
                  "llm": _digest({key: context[key] for key in CONTEXT_FIELDS}),
                  "memory": _digest("no research memory supplied"), "skills": _digest("no skills supplied"),
                  "environment": _digest(environment),
                  "scorer": _digest("exact choice v1"),
                  "operations": _digest({"implementation": implementation,
                                         "native_limit": NATIVE_LIMIT, "local_seconds": TURN_SECONDS,
                                         "interrupt_margin": INTERRUPT_MARGIN})}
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


def register(ledger, selection, confirmation, context, model_holdout_sha256, *, evaluation=None):
    methods, conditions = _bindings(context)
    if evaluation is not None and context.get("meter_backend") != "openai":
        raise ValueError("evaluation policy requires the authenticated metered selection backend")
    return ledger.register(_validated(selection)[0], _validated(confirmation)[0], [0],
                           model_holdout_sha256, methods, conditions, BUDGET, evaluation=evaluation)


def _verify_preflight(codex, started, context):
    observed = {"model": started.model, "provider": started.model_provider, "cli_version": started.thread.cli_version,
                "effort": started.reasoning_effort.value if started.reasoning_effort is not None else None}
    server = codex.metadata.serverInfo
    reported_version = (server.version or "").split(maxsplit=1) if server is not None else []
    if started.thread.turns or observed != context or reported_version[:1] != [context["cli_version"]]:
        raise ValueError("preflight model context differs from registration")
    return observed


def _request(case, method):
    return f"{INSTRUCTIONS}\n{METHODS[method]}\nCase data:\n{_json(case['input'])}"


def _observe(entry, case, context, workspace, output, limit, deadline, *, snapshot=False, meter_url=None):
    workspace.mkdir()
    budget_config = (f'features.rollout_budget={{enabled=true,limit_tokens={limit},'
                     f'reminder_at_remaining_tokens=[{limit // 2}],sampling_token_weight=1.0,prefill_token_weight=1.0}}')
    overrides = CONFIG + (budget_config,)
    request = _request(case, entry["method"])
    home = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex")))
    env = None
    if context["provider"] == LOCAL_PROVIDER:
        if meter_url is None:
            raise ValueError("metered observation requires a private endpoint")
        home = workspace / "provider-home"
        home.mkdir()
        env = provider_environment(home)
        overrides = provider_overrides(overrides, context["model"], meter_url)
    config = CodexConfig(cwd=str(workspace), config_overrides=overrides, env=env)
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
        if meter_url is not None:
            configured = codex._client._request_raw("config/read", {"cwd": str(workspace), "includeLayers": False})["config"]
            provider = configured["model_providers"][LOCAL_PROVIDER]
            if (provider.get("base_url") != meter_url or provider.get("requires_openai_auth") is not False
                    or provider.get("supports_websockets") is not False):
                raise ValueError("effective provider route differs from the trial endpoint")
        entry["instruction_sources_sha256"] = instruction_sources_sha256(started)
        if not snapshot and entry["instruction_sources_sha256"] != context["instruction_sources_sha256"]:
            raise ValueError("instruction sources differ from registration before sending the case")
        verify_mcp_scope(codex, thread)
        timeout = deadline - time.monotonic() - INTERRUPT_MARGIN
        if timeout <= 0:
            raise TimeoutError("insufficient local time to start the model request")
        entry.update(status="running", request_sha256=_digest({"prompt": request, "schema": SCHEMA}))
        _write(output, entry)
        result = run_turn(thread, request, timeout_seconds=timeout, output_schema=SCHEMA)
        entry["turn_id"] = result.id
        sdk_usage = result.usage.model_dump(mode="json") if result.usage is not None else None
        entry["sdk_usage"] = sdk_usage
        _write(output, entry)
        answer = _response(result, SCHEMA)
        identity = verify_thread_identity(codex, thread.id, None, None)
        sessions = home / "sessions"
        usage = collect_tree(codex, [thread.id], sessions, max_threads=1)
        entry.update(answer=answer, identity=identity, usage=usage)
        _write(output, entry)
        if sdk_usage is None:
            raise ValueError("SDK token usage notification is missing")
        log = _log_path(thread.id, session_root=sessions)
        log_hash = _verify_log(log, thread.id, request, answer, usage, sdk_usage=sdk_usage, turn_id=result.id)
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
        entry["status"] = "observed"


def _provider_receipt(path, arm, slot, entry):
    with closing(Registry(path)) as registry:
        attempt = registry.get_attempt(slot)
    usage = attempt["result"]
    if (attempt["trial_id"] != arm or attempt["stage"] != "provider-request" or attempt["status"] != "succeeded"
            or usage["status"] != "completed" or attempt["external_job_id"] != f"{slot}:{usage['request_sha256']}"):
        raise ValueError("trial has no matching completed provider request")
    sdk = entry["sdk_usage"]["total"]
    response_hash = hashlib.sha256(json.dumps([usage["response_id"]], separators=(",", ":")).encode()).hexdigest()
    if (response_hash != entry["usage"]["response_ids_sha256"]
            or any(sdk[field] != usage[field] for field in ("input_tokens", "output_tokens", "total_tokens"))):
        raise ValueError("provider response ID or usage disagrees with the SDK")
    return {"id": slot, **usage}


def _response_meter(path, arm, context, upstream=None):
    return ResponseMeter(path, arm, model=context["model"], token_budget=BUDGET["llm_tokens"],
                         request_budget=BUDGET["max_trials"], output_limit=METER_OUTPUT_LIMIT, upstream=upstream)


def _worker(request_file, *, fixture_upstream=None):
    job = _read(request_file)
    output = Path(job["checkpoint"])
    entry = {"method": job["method"], "status": "starting", "usage": None}
    try:
        context, deadline = job["context"], job["deadline"]
        arguments = (entry, job["case"], context, Path(job["workspace"]), output, job["native_limit"], deadline)
        metering = job["metering"]
        if context["provider"] == LOCAL_PROVIDER:
            backend = context["meter_backend"]
            if backend == "fixture" and fixture_upstream is not None:
                upstream = fixture_upstream
            elif backend == "openai" and fixture_upstream is None:
                upstream = OpenAIResponses(os.environ.get("NUMERAI_META_OPENAI_API_KEY"))
            else:
                raise ValueError("meter backend differs from registration")
            path, arm = metering["path"], metering["arm"]
            meter = _response_meter(path, arm, context, upstream)
            slot = GenerationSlot(metering["slot"], _request(job["case"], entry["method"]), SCHEMA, deadline)
            with metered_endpoint(meter, slot=slot) as url:
                _observe(*arguments, snapshot=job["snapshot"], meter_url=url)
            entry["provider_usage"] = _provider_receipt(path, arm, slot.id, entry)
        else:
            _observe(*arguments, snapshot=job["snapshot"])
    except Exception as exc:
        status = "deadline_exceeded" if isinstance(exc, TimeoutError) else "failed"
        entry.update(status=status, error_type=type(exc).__name__)
    finally:
        _write(output, entry)


def _bounded_observe(entry, case, context, workspace, checkpoint, limit, deadline, *, snapshot=False, metering=None):
    request = checkpoint.with_name(checkpoint.stem + "-request.json")
    _write(request, {"case": case, "context": context, "method": entry["method"], "workspace": str(workspace),
                     "checkpoint": str(checkpoint), "native_limit": limit, "deadline": deadline, "snapshot": snapshot,
                     "metering": metering})
    try:
        # On Windows a venv's redirector can spawn a process before it enters the Job.
        run_deadlined([sys._base_executable, "-S", "-c", WORKER, sys.executable, str(request)], deadline)
        if not checkpoint.is_file():
            raise RuntimeError("trial worker did not save an observation")
    finally:
        request.unlink(missing_ok=True)
        if checkpoint.is_file():
            entry.update(_read(checkpoint))


def snapshot_context(context_file, directory):
    """評価課題を使わない短いSDK試行で、登録する開始条件を保存する。"""
    context = _read(context_file)
    _check_context(context, CONTEXT_FIELDS)
    _check_meter_key(context)
    directory = Path(directory).resolve()
    directory.mkdir(exist_ok=False)
    entry = {"method": "control", "status": "starting"}
    report = {"purpose": "synthetic starting-context snapshot", "usage_complete": False, "observation": entry}
    output = directory / "report.json"
    _write(output, report)
    try:
        case = {"input": {"question": "For this setup check, return choice A."}}
        metering = None
        if context["provider"] == LOCAL_PROVIDER:
            metering = {"path": str(directory / "provider.sqlite"), "arm": "snapshot", "slot": _digest("snapshot")}
        _bounded_observe(entry, case, context, directory / "workspace", directory / "checkpoint.json",
                         NATIVE_LIMIT, time.monotonic() + TURN_SECONDS, snapshot=True, metering=metering)
        if entry["status"] != "observed" or entry["answer"]["choice"] != "A":
            raise ValueError("starting-context snapshot did not answer the setup check")
        registered = {**context, **{key: entry[key] for key in INPUT_FIELDS}}
        _write(directory / "context.json", registered)
    except Exception:
        entry["status"] = "failed"
        raise
    finally:
        _write(output, report)
    return registered


def _check_meter_key(context):
    if context.get("meter_backend") == "openai" and not os.environ.get("NUMERAI_META_OPENAI_API_KEY"):
        raise ValueError("metered OpenAI selection requires NUMERAI_META_OPENAI_API_KEY")


def run(ledger, study_id, selection, context, directory):
    cases, answers = _validated(selection)
    methods, conditions = _bindings(context)
    _check_meter_key(context)
    plan, _ = ledger._plan(study_id, "selection")
    if "evaluation" in plan and context.get("meter_backend") != "openai":
        raise ValueError("evaluation policy requires the authenticated metered selection backend")
    if (plan["methods"], plan["conditions"], plan["budget"], plan["suites"]["selection"]["suite"]["seeds"]) != (
            methods, conditions, BUDGET, [0]):
        raise ValueError("runner conditions differ from registration")

    directory = Path(directory).resolve()
    directory.mkdir(exist_ok=False)
    workspaces = directory / "workspaces"
    workspaces.mkdir()
    checkpoints = directory / "checkpoints"
    checkpoints.mkdir()
    output = directory / "report.json"
    schedule = [("control", cases[0]), ("candidate", cases[0]), ("candidate", cases[1]), ("control", cases[1])]
    entries = [{"method": method, "task_id": case["id"], "seed": 0, "status": "pending", "usage": None}
               for method, case in schedule]
    totals = {method: {"trials": 0, "observed_tokens": 0, "wall_seconds": 0.0} for method in METHODS}
    report = {"study_id": study_id, "status": "preparing", "usage_complete": False, "eligible": False,
              "observations": entries, "totals": totals}
    meter_path = directory / "provider.sqlite"
    arms = {}
    response_ids = set()
    _write(output, report)
    try:
        report["reservation"] = ledger.reserve(study_id, "selection", cases)
        if context["provider"] == LOCAL_PROVIDER:
            for method in METHODS:
                arm = f"{study_id}:selection:{method}"
                _response_meter(meter_path, arm, context)
                arms[method] = arm
            report["metering"] = {"backend": context["meter_backend"], "database": meter_path.name, "arms": arms}
        for index, (entry, (_, case)) in enumerate(zip(entries, schedule), start=1):
            total = totals[entry["method"]]
            limit = min(NATIVE_LIMIT, BUDGET["llm_tokens"] - total["observed_tokens"])
            timeout = min(TURN_SECONDS, BUDGET["wall_seconds"] - total["wall_seconds"])
            if limit < 2 or timeout <= 0 or total["trials"] >= BUDGET["max_trials"]:
                break
            checkpoint = checkpoints / f"{index}.json"
            started = time.monotonic()
            entry.update(status="starting", native_limit=limit, checkpoint=checkpoint.relative_to(directory).as_posix())
            options = {}
            if arms:
                arm = arms[entry["method"]]
                slot = _digest([arm, case["id"], entry["seed"]])
                entry["provider_slot"] = slot
                options["metering"] = {"path": str(meter_path), "arm": arm, "slot": slot}
            total["trials"] += 1
            _write(output, report)
            try:
                _bounded_observe(entry, case, context, workspaces / str(index), checkpoint, limit, started + timeout,
                                 **options)
                if entry["status"] == "observed":
                    if arms:
                        receipt = entry["provider_usage"]
                        if receipt["id"] != entry["provider_slot"] or receipt["response_id"] in response_ids:
                            raise ValueError("provider receipt belongs to a different or already scored trial")
                        response_ids.add(receipt["response_id"])
                    entry["success"] = entry["answer"]["choice"] == answers[case["id"]]["choice"]
            except Exception as exc:
                status = "deadline_exceeded" if isinstance(exc, TimeoutError) else "failed"
                entry.update(status=status, error_type=type(exc).__name__)
            finally:
                entry["wall_seconds"] = time.monotonic() - started
                total["wall_seconds"] += entry["wall_seconds"]
                if entry["usage"] is not None:
                    total["observed_tokens"] += entry["usage"]["total_tokens"]
                _write(output, report)
            if entry["status"] != "observed":
                break
            if total["observed_tokens"] > BUDGET["llm_tokens"] or total["wall_seconds"] > BUDGET["wall_seconds"]:
                entry["status"] = "observed_budget_exceeded"
                break
    finally:
        report["status"] = "observed" if all(entry["status"] == "observed" for entry in entries) else "incomplete"
        if "metering" in report:
            with closing(Registry(meter_path)) as registry:
                budget = Budget(registry)
                report["metering"]["remaining"] = {method: budget.remaining(arm) for method, arm in arms.items()}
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
    register_args.add_argument("--evaluation")
    run_args = actions.add_parser("run")
    run_args.add_argument("study_id")
    run_args.add_argument("selection")
    run_args.add_argument("directory")
    args = parser.parse_args()
    context, selection = _read(args.context), _read(args.selection)
    with closing(SuiteLedger(args.database)) as ledger:
        if args.action == "register":
            evaluation = _read(args.evaluation) if args.evaluation is not None else None
            print(register(ledger, selection, _read(args.confirmation), context, args.model_holdout_sha256,
                           evaluation=evaluation))
            return
        if context.get("meter_backend") == "fixture":
            parser.error("the fixture backend is available only to the local integration harness")
        report = run(ledger, args.study_id, selection, context, args.directory)
    print(_json({"status": report["status"], "totals": report["totals"]}))
    if report["status"] != "observed":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
