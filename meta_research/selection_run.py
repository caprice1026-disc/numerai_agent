"""台帳に登録済みの選択・確認課題で回答と使用量を観測する。"""

import argparse
from contextlib import closing, nullcontext
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time

from openai_codex import Codex, CodexConfig, Thread
from openai_codex.generated.v2_all import ThreadStartParams

from meta_research.exploratory import _write
from meta_research.meter_isolation import ISOLATED_CONFIG, SDK_VERSION, SOURCES, isolated_container, isolated_observe
from meta_research.meter_isolation import verify_boundary_record
from meta_research.real_case_shadow import METHODS as SHADOW_METHODS, NATIVE_LIMIT
from meta_research.response_meter import GenerationSlot, LOCAL_PROVIDER, OpenAIResponses, ResponseMeter, metered_endpoint
from meta_research.response_meter import provider_environment, provider_overrides
from meta_research.selection_context import initial_input_sha256, instruction_sources_sha256, read_context
from meta_research.selection_context import verify_preflight as _verify_preflight
from meta_research.selection_profiles import DEFAULT_PROFILE, get_profile
from meta_research.shadow import _hash
from meta_research import suite_ledger
from meta_research.suite_ledger import SuiteLedger, _digest, _read
from orchestrator.agent_toy import _response
from orchestrator.budget import Budget
from orchestrator.sdk_probe import run_turn, verify_mcp_scope, verify_thread_identity
from orchestrator.session_log import _log_path, _verify_log
from orchestrator.thread_usage import collect_tree
from orchestrator.windows_research_sandbox import _verify_native_budget
from orchestrator.worker_deadline import run_deadlined
from registry.store import Registry, _json


METHODS = {"control": SHADOW_METHODS["control"], "candidate": SHADOW_METHODS["structured"]}
INSTRUCTIONS, SCHEMA = DEFAULT_PROFILE.instructions, DEFAULT_PROFILE.schema
CONFIG = ISOLATED_CONFIG
CONTEXT_FIELDS = {"model", "effort", "provider", "cli_version"}
INPUT_FIELDS = {"instruction_sources_sha256", "initial_input_sha256"}
ISOLATION_FIELDS = {"wire_template_sha256", "isolated_sources_sha256"}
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
    if isinstance(context, dict) and "task_profile" in context:
        get_profile(context)
        fields = fields | {"task_profile"}
    if isinstance(context, dict) and context.get("provider") == LOCAL_PROVIDER:
        fields = fields | {"meter_backend"}
        if context.get("meter_backend") not in {"openai", "fixture"}:
            raise ValueError("metered context requires a fixed backend")
        if "isolation_image" in context:
            image = context["isolation_image"]
            if not isinstance(image, str) or not re.fullmatch(r"sha256:[a-f0-9]{64}", image):
                raise ValueError("isolated context requires a fixed image ID")
            if context.get("cli_version") != SDK_VERSION:
                raise ValueError("isolated context requires the pinned SDK version")
            fields = fields | {"isolation_image"}
            if INPUT_FIELDS <= fields:
                fields = fields | ISOLATION_FIELDS
                if not all(_hash(context.get(field)) for field in ISOLATION_FIELDS):
                    raise ValueError("isolated context requires frozen source and provider input digests")
    if not isinstance(context, dict) or set(context) != fields or not all(
            isinstance(value, str) and value for value in context.values()):
        raise ValueError("registered context has missing or invalid fields")


def _bindings(context):
    _check_context(context, CONTEXT_FIELDS | INPUT_FIELDS)
    if not all(_hash(context[key]) for key in INPUT_FIELDS):
        raise ValueError("registered initial input requires SHA-256 commitments")
    profile = get_profile(context)
    methods = {name: _digest({"instructions": profile.instructions, "method": text, "schema": profile.schema})
               for name, text in METHODS.items()}
    root = Path(__file__).resolve().parents[1]
    files = (
        "meta_research/selection_run.py", "meta_research/selection_context.py", "meta_research/response_meter.py",
        "meta_research/provider_transport.py", "meta_research/suite_ledger.py", "orchestrator/session_log.py",
        "meta_research/selection_profiles.py", "meta_research/selection_audit.py", "meta_research/real_case_shadow.py",
        "meta_research/exploratory.py",
        "orchestrator/worker_deadline.py")
    if context.get("isolation_image"):
        files = (*files, *SOURCES)
    implementation = {name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in files}
    environment = {"config": CONFIG, **{key: context[key] for key in INPUT_FIELDS}}
    if context.get("provider") == LOCAL_PROVIDER:
        environment.update(meter_backend=context["meter_backend"], output_limit=METER_OUTPUT_LIMIT,
                           provider=provider_overrides(CONFIG, context["model"], "http://127.0.0.1:0/v1"))
    if context.get("isolation_image"):
        if _digest({name: implementation[name] for name in SOURCES}) != context["isolated_sources_sha256"]:
            raise ValueError("isolated SDK sources changed after the snapshot")
        environment.update(isolation_image=context["isolation_image"], **{key: context[key] for key in ISOLATION_FIELDS})
    conditions = {"model": _digest(profile.model),
                  "llm": _digest({key: context[key] for key in CONTEXT_FIELDS}),
                  "memory": _digest("no research memory supplied"), "skills": _digest("no skills supplied"),
                  "environment": _digest(environment),
                  "scorer": _digest(profile.rubric),
                  "operations": _digest({"implementation": implementation,
                                         "native_limit": None if context.get("isolation_image") else NATIVE_LIMIT,
                                         "local_seconds": TURN_SECONDS,
                                         "interrupt_margin": INTERRUPT_MARGIN})}
    return methods, conditions


def _validated(pack, profile=DEFAULT_PROFILE):
    cases, answers = pack["cases"], pack["answers"]
    if len(cases) != BUDGET["max_trials"] or set(answers) != {case["id"] for case in cases}:
        raise ValueError("the pack must contain two cases and a key for each")
    for case in cases:
        key = answers[case["id"]]
        if not profile.valid_key(key) or case["rubric_sha256"] != _digest({"protocol": profile.rubric, "key": key}):
            raise ValueError("answer key differs from the frozen rubric")
    return sorted(cases, key=lambda case: case["id"]), answers


def confirmation_commitment_payload(selection, confirmation, context, model_holdout_sha256, evaluation):
    """評価側で本文と採点キーを検証し、登録側に渡すハッシュだけを出力する。"""
    methods, conditions = _bindings(context)
    _check_evaluation_backend(context)
    profile = get_profile(context)
    selected = _validated(selection, profile)[0]
    confirmed = _validated(confirmation, profile)[0]
    return suite_ledger.confirmation_commitment_payload(selected, confirmed, [0],
                                                        model_holdout_sha256, methods, conditions, BUDGET, evaluation)


def register(ledger, selection, confirmation, context, model_holdout_sha256, *, evaluation=None,
             confirmation_signature=None):
    methods, conditions = _bindings(context)
    profile = get_profile(context)
    if evaluation is not None:
        _check_evaluation_backend(context)
    if confirmation_signature is None:
        confirmation = _validated(confirmation, profile)[0]
    elif (not isinstance(confirmation, dict) or not isinstance(confirmation.get("cases"), dict)
          or len(confirmation["cases"]) != BUDGET["max_trials"]):
        raise ValueError("a confirmation commitment must cover two cases")
    return ledger.register(_validated(selection, profile)[0], confirmation, [0], model_holdout_sha256, methods, conditions,
                           BUDGET, evaluation=evaluation, confirmation_signature=confirmation_signature)


def _check_evaluation_backend(context):
    if context.get("meter_backend") != "openai" or not context.get("isolation_image"):
        raise ValueError("evaluation policy requires authenticated metering in an isolated container")


def _request(case, method, profile=DEFAULT_PROFILE):
    return f"{profile.instructions}\n{METHODS[method]}\nCase data:\n{_json(case['input'])}"


def _observe(entry, case, context, workspace, output, limit, deadline, *, snapshot=False, meter_url=None):
    workspace.mkdir()
    budget_config = (f'features.rollout_budget={{enabled=true,limit_tokens={limit},'
                     f'reminder_at_remaining_tokens=[{limit // 2}],sampling_token_weight=1.0,prefill_token_weight=1.0}}')
    overrides = CONFIG + (budget_config,)
    profile = get_profile(context)
    request = _request(case, entry["method"], profile)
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
        entry.update(status="running", request_sha256=_digest({"prompt": request, "schema": profile.schema}))
        _write(output, entry)
        result = run_turn(thread, request, timeout_seconds=timeout, output_schema=profile.schema)
        entry["turn_id"] = result.id
        sdk_usage = result.usage.model_dump(mode="json") if result.usage is not None else None
        entry["sdk_usage"] = sdk_usage
        _write(output, entry)
        answer = _response(result, profile.schema)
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
    if "wire_template_sha256" in entry and usage.get("answer_sha256") != _digest(entry["answer"]):
        raise ValueError("provider and SDK reported different answers")
    return {"id": slot, **usage}


def _response_meter(path, arm, context, upstream=None):
    return ResponseMeter(path, arm, model=context["model"], token_budget=BUDGET["llm_tokens"],
                         request_budget=BUDGET["max_trials"], output_limit=METER_OUTPUT_LIMIT, upstream=upstream)


def _isolated_worker(entry, job, slot, meter):
    context = job["context"]
    _, template, proof, admitted = isolated_observe(
        job["container_id"], slot, context["model"], meter=meter, output_limit=METER_OUTPUT_LIMIT,
        effort=context["effort"], instruction_sources=context.get("instruction_sources_sha256"),
        transcript_path=Path(job["workspace"]) / "session.jsonl" if meter is not None else None)
    entry["wire_template_sha256"] = template
    if meter is None:
        entry["status"] = "captured"
        return
    if not admitted:
        raise ValueError("host refused isolated generation")
    entry.update(proof, request_sha256=_digest({"prompt": slot.prompt, "schema": slot.schema}))
    get_profile(context).validate_answer(entry["answer"])
    if not job["snapshot"] and any(entry[key] != context[key] for key in INPUT_FIELDS):
        raise ValueError("recorded isolated input differs from registration")


def _worker(request_file, *, fixture_upstream=None):
    job = _read(request_file)
    output = Path(job["checkpoint"])
    entry = {"method": job["method"], "status": "starting", "usage": None}
    try:
        context, deadline = job["context"], job["deadline"]
        arguments = (entry, job["case"], context, Path(job["workspace"]), output, job["native_limit"], deadline)
        metering = job["metering"]
        if context["provider"] == LOCAL_PROVIDER:
            profile = get_profile(context)
            prompt = _request(job["case"], entry["method"], profile)
            if job["capture"]:
                _isolated_worker(entry, job, GenerationSlot("capture", prompt, profile.schema, deadline), None)
                return
            path, arm = metering["path"], metering["arm"]
            backend = context["meter_backend"]
            meter = _response_meter(path, arm, context)
            if backend == "fixture" and fixture_upstream is not None:
                meter.upstream = fixture_upstream
            elif backend == "openai" and fixture_upstream is None:
                meter.upstream = OpenAIResponses(os.environ.get("NUMERAI_META_OPENAI_API_KEY"), path=path, study_arm=arm,
                                                 request_budget=BUDGET["max_trials"])
            else:
                raise ValueError("meter backend differs from registration")
            slot = GenerationSlot(metering["slot"], prompt, profile.schema, deadline,
                                  template_sha256=context.get("wire_template_sha256"))
            if job["container_id"] is not None:
                _isolated_worker(entry, job, slot, meter)
            else:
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


def _bounded_observe(entry, case, context, workspace, checkpoint, limit, deadline, *, snapshot=False, metering=None,
                     capture=False):
    request = checkpoint.with_name(checkpoint.stem + "-request.json")
    image = context.get("isolation_image")
    container = isolated_container(workspace, image, context["model"], deadline) if image else nullcontext((None, None, None))
    try:
        with container as (job, manifest, state):
            sources_hash = _digest(manifest) if image else None
            if context.get("isolated_sources_sha256", sources_hash) != sources_hash:
                raise ValueError("staged SDK sources differ from registration")
            _write(request, {"case": case, "context": context, "method": entry["method"], "workspace": str(workspace),
                             "checkpoint": str(checkpoint), "native_limit": limit, "deadline": deadline, "snapshot": snapshot,
                             "metering": metering, "container_id": job, "capture": capture})
            # On Windows a venv's redirector can spawn a process before it enters the Job.
            run_deadlined([sys._base_executable, "-S", "-c", WORKER, sys.executable, str(request)], deadline)
            if not checkpoint.is_file():
                raise RuntimeError("trial worker did not save an observation")
    finally:
        request.unlink(missing_ok=True)
        if checkpoint.is_file():
            entry.update(_read(checkpoint))
    if image:
        if state["Status"] != "exited" or state["ExitCode"] != 0:
            raise ValueError("isolated trial did not exit cleanly")
        entry.update(container_exit_confirmed=True, isolation_image=image, isolated_sources_sha256=sources_hash)
        if entry["status"] == "observed":
            boundary = {"config": state["config"], "state": {name: state[name] for name in ("Status", "ExitCode")}}
            verify_boundary_record(boundary, image, sources_hash)
            content = (_json(boundary) + "\n").encode("utf-8")
            with (workspace / "boundary.json").open("xb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            entry["boundary_sha256"] = hashlib.sha256(content).hexdigest()


def snapshot_context(context_file, directory):
    """評価課題を使わない短いSDK試行で、登録する開始条件を保存する。"""
    context = _read(context_file)
    _check_context(context, CONTEXT_FIELDS)
    _check_meter_key(context)
    profile = get_profile(context)
    directory = Path(directory).resolve()
    directory.mkdir(exist_ok=False)
    entry = {"method": "control", "status": "starting"}
    report = {"purpose": "synthetic starting-context snapshot", "usage_complete": False, "observation": entry}
    output = directory / "report.json"
    _write(output, report)
    try:
        case = {"input": profile.probe_input}
        if context.get("isolation_image"):
            captured = {"method": "control", "status": "starting"}
            report["capture"] = captured
            _bounded_observe(captured, case, context, directory / "capture", directory / "capture.json",
                             None, time.monotonic() + TURN_SECONDS, snapshot=True, capture=True)
            if captured["status"] != "captured":
                raise ValueError("provider input template capture failed")
            context.update({key: captured[key] for key in ISOLATION_FIELDS})
        metering = None
        if context["provider"] == LOCAL_PROVIDER:
            metering = {"path": str(directory / "provider.sqlite"), "arm": "snapshot", "slot": _digest("snapshot")}
        _bounded_observe(entry, case, context, directory / "workspace", directory / "checkpoint.json",
                         None if context.get("isolation_image") else NATIVE_LIMIT,
                         time.monotonic() + TURN_SECONDS, snapshot=True, metering=metering)
        if entry["status"] != "observed" or not profile.matches(entry["answer"], profile.probe_answer):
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
        raise ValueError("metered OpenAI execution requires NUMERAI_META_OPENAI_API_KEY")


def _check_registered_stage(ledger, study_id, stage, context):
    methods, conditions = _bindings(context)
    _check_meter_key(context)
    plan, entry = ledger._plan(study_id, stage)
    if stage == "confirmation" and plan.get("version") != 2:
        raise ValueError("confirmation requires a preregistered evaluator attestation policy")
    if "evaluation" in plan:
        _check_evaluation_backend(context)
    if (plan["methods"], plan["conditions"], plan["budget"], entry["suite"]["seeds"]) != (methods, conditions, BUDGET, [0]):
        raise ValueError("runner conditions differ from registration")


def run(ledger, study_id, selection, context, directory):
    _check_registered_stage(ledger, study_id, "selection", context)
    cases, answers = _validated(selection, get_profile(context))

    def reserve():
        return ledger.reserve(study_id, "selection", cases), cases, answers

    return _run_stage(study_id, "selection", context, directory, reserve)


def run_confirmation(ledger, study_id, confirmation_path, context, directory):
    """評価側で署名の確認と予約を経て、未使用課題を実行する。"""
    _check_registered_stage(ledger, study_id, "confirmation", context)
    profile = get_profile(context)

    def reserve():
        return ledger.reserve_confirmation(study_id, lambda: _validated(_read(confirmation_path), profile))

    return _run_stage(study_id, "confirmation", context, directory, reserve)


def _run_stage(study_id, stage, context, directory, reserve):
    profile = get_profile(context)
    directory = Path(directory).resolve()
    directory.mkdir(exist_ok=False)
    workspaces = directory / "workspaces"
    workspaces.mkdir()
    checkpoints = directory / "checkpoints"
    checkpoints.mkdir()
    output = directory / "report.json"
    entries = []
    totals = {method: {"trials": 0, "observed_tokens": 0, "wall_seconds": 0.0} for method in METHODS}
    report = {"study_id": study_id, "stage": stage, "status": "preparing", "usage_complete": False, "eligible": False,
              "observations": entries, "totals": totals}
    meter_path = directory / "provider.sqlite"
    arms = {}
    response_ids = set()
    _write(output, report)
    try:
        report["reservation"], cases, answers = reserve()
        schedule = [("control", cases[0]), ("candidate", cases[0]), ("candidate", cases[1]), ("control", cases[1])]
        entries.extend({"method": method, "task_id": case["id"], "seed": 0, "status": "pending", "usage": None}
                       for method, case in schedule)
        _write(output, report)
        if context["provider"] == LOCAL_PROVIDER:
            for method in METHODS:
                arm = f"{study_id}:{stage}:{method}"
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
            entry.update(status="starting", checkpoint=checkpoint.relative_to(directory).as_posix())
            if not context.get("isolation_image"):
                entry["native_limit"] = limit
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
                    entry["success"] = profile.matches(entry["answer"], answers[case["id"]])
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
        report["status"] = "observed" if entries and all(entry["status"] == "observed" for entry in entries) else "incomplete"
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
    snapshot_args = actions.add_parser("snapshot")
    snapshot_args.add_argument("directory")
    prepare_args = actions.add_parser("prepare-confirmation")
    prepare_args.add_argument("selection")
    prepare_args.add_argument("confirmation")
    prepare_args.add_argument("model_holdout_sha256")
    prepare_args.add_argument("evaluation")
    prepare_args.add_argument("payload")
    register_args = actions.add_parser("register")
    register_args.add_argument("selection")
    register_args.add_argument("confirmation")
    register_args.add_argument("model_holdout_sha256")
    register_args.add_argument("--evaluation")
    register_args.add_argument("--confirmation-signature")
    run_args = actions.add_parser("run")
    run_args.add_argument("study_id")
    run_args.add_argument("selection")
    run_args.add_argument("directory")
    confirmation_args = actions.add_parser("confirm")
    confirmation_args.add_argument("study_id")
    confirmation_args.add_argument("confirmation")
    confirmation_args.add_argument("directory")
    args = parser.parse_args()
    context = _read(args.context)
    if args.action != "register" and context.get("meter_backend") == "fixture":
        parser.error("the fixture backend is available only to the local integration harness")
    if args.action == "snapshot":
        snapshot_context(args.context, args.directory)
        print(str(Path(args.directory).resolve() / "context.json"))
        return
    if args.action == "prepare-confirmation":
        payload = confirmation_commitment_payload(_read(args.selection), _read(args.confirmation), context,
                                                  args.model_holdout_sha256, _read(args.evaluation))
        with Path(args.payload).open("xb") as stream:
            stream.write(payload)
        print(_json({"payload_sha256": hashlib.sha256(payload).hexdigest()}))
        return
    with closing(SuiteLedger(args.database)) as ledger:
        if args.action == "register":
            evaluation = _read(args.evaluation) if args.evaluation is not None else None
            signature = None
            if args.confirmation_signature is not None:
                with Path(args.confirmation_signature).open("r", encoding="ascii") as stream:
                    signature = stream.read(4097)
            print(register(ledger, _read(args.selection), _read(args.confirmation), context, args.model_holdout_sha256,
                           evaluation=evaluation, confirmation_signature=signature))
            return
        if args.action == "confirm":
            try:
                report = run_confirmation(ledger, args.study_id, args.confirmation, context, args.directory)
            except ValueError as exc:
                parser.exit(1, f"confirmation could not start: {exc}\n")
            except OSError:
                parser.exit(1, "confirmation pack or output is unavailable\n")
        else:
            report = run(ledger, args.study_id, _read(args.selection), context, args.directory)
    print(_json({"status": report["status"], "totals": report["totals"]}))
    if report["status"] != "observed":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
