"""隔離比較の採点と観測を、評価担当側の保存済み資料で再照合する。"""

import argparse
from contextlib import closing
import hashlib
import json
import math
from pathlib import Path
import sqlite3

from meta_research import selection_run as runner
from meta_research.evaluator_attestation import PROOF_FIELDS
from meta_research.meter_isolation import ISOLATED_WORKSPACE, SOURCES, verify_boundary_record
from meta_research.selection_context import initial_input_sha256, read_context
from meta_research.selection_provider_audit import audit_provider
from meta_research.shadow import _hash
from meta_research.suite_ledger import SuiteLedger, _cases, _digest, _exposure_keys, _read, _reservation
from orchestrator.session_log import _verify_log
from registry.store import _json


def _check_recorded_attestation(encoded):
    attestation = json.loads(encoded)
    if not isinstance(attestation, dict) or set(attestation) != {"proof", "signature"}:
        raise ValueError("invalid recorded evaluator attestation")
    proof, signature = attestation["proof"], attestation["signature"]
    if (not isinstance(proof, dict) or set(proof) != PROOF_FIELDS or not all(_hash(value) for value in proof.values())
            or not isinstance(signature, str) or len(signature) > 4096 or not signature.isascii()
            or not signature.startswith("-----BEGIN SSH SIGNATURE-----\n")
            or not signature.endswith("\n-----END SSH SIGNATURE-----")):
        raise ValueError("invalid recorded evaluator attestation")


def _registered_stage(database, study_id, cases, context, report, stage, *, allow_recorded):
    methods, conditions = runner._bindings(context)
    with closing(SuiteLedger(database, read_only=True)) as ledger:
        ledger.connection.execute("BEGIN")
        plan, entry = ledger._plan(study_id, stage)
        if (plan["version"] not in (1, 2) or plan["methods"] != methods or plan["conditions"] != conditions
                or plan["budget"] != runner.BUDGET or entry["suite"]["seeds"] != [0]
                or entry["cases"] != _cases(cases) or report["reservation"] != _reservation(plan, entry)):
            raise ValueError(f"{stage} evidence differs from registration")
        if plan["version"] == 2:
            runner._check_evaluation_backend(context)
        stages = {name: (reserved, result, completed) for name, reserved, result, completed in ledger.connection.execute(
            "SELECT stage, reserved_at, result, completed_at FROM stages WHERE study_id=?", (study_id,))}
        expected_stages = {"selection"} if stage == "selection" else {"selection", "confirmation"}
        if set(stages) != expected_stages or not stages[stage][0]:
            raise ValueError(f"audit requires a pending {stage} with the registered stage order")
        result, completed = stages[stage][1:]
        recorded = (result, completed) != (None, None)
        if recorded and (not allow_recorded or plan["version"] != 2 or not completed or result is None
                         or not isinstance(json.loads(result), dict)):
            raise ValueError(f"audit requires a pending {stage} with the registered stage order")
        attestations = {name: (challenge, proof) for name, challenge, proof in ledger.connection.execute(
            "SELECT stage, challenge, attestation FROM stage_attestations WHERE study_id=?", (study_id,))}
        if (plan["version"] == 1 and attestations) or (plan["version"] == 2 and (
                set(attestations) != expected_stages or not all(_hash(record[0]) for record in attestations.values())
                or (not recorded and attestations[stage][1] is not None))):
            raise ValueError(f"evaluator state differs from the pending {stage}")
        if recorded and attestations[stage][1] is not None:
            _check_recorded_attestation(attestations[stage][1])
        if stage == "confirmation":
            if plan["version"] != 2 or not all(stages["selection"]) or attestations["selection"][1] is None:
                raise ValueError("confirmation audit requires a completed and attested selection")
            ledger._verify_selection_for_confirmation(study_id)
        seen = ledger._seen()
        selected = _exposure_keys(plan["suites"]["selection"]["cases"])
        confirmed = _exposure_keys(plan["suites"]["confirmation"]["cases"])
        if (not selected <= seen or (stage == "selection" and confirmed & seen)
                or (stage == "confirmation" and not confirmed <= seen)):
            raise ValueError(f"registered case exposure differs from the {stage} run")
        return "confirmation" in stages


def _execution_record(row, context, workspace, prompt, answer):
    if (row["container_exit_confirmed"] is not True or row["interfaces"] != ["lo"]
            or row["isolation_image"] != context["isolation_image"] or row["sdk_version"] != context["cli_version"]
            or any(row[key] != context[key] for key in runner.INPUT_FIELDS | runner.ISOLATION_FIELDS)
            or row["request_sha256"] != _digest({"prompt": prompt, "schema": runner.SCHEMA})):
        raise ValueError("trial differs from the registered isolated execution")
    sources = workspace / "sources"
    files = {path.relative_to(sources).as_posix() for path in sources.rglob("*") if path.is_file()}
    if files != set(SOURCES):
        raise ValueError("trial contains an unexpected or missing staged source")
    sources_sha256 = _digest({name: hashlib.sha256((sources / name).read_bytes()).hexdigest() for name in sorted(files)})
    if sources_sha256 != context["isolated_sources_sha256"]:
        raise ValueError("staged sources differ from registration")
    boundary = (workspace / "boundary.json").read_bytes()
    if hashlib.sha256(boundary).hexdigest() != row["boundary_sha256"]:
        raise ValueError("archived Docker record differs from the trial")
    verify_boundary_record(json.loads(boundary), context["isolation_image"], sources_sha256)
    log = workspace / "session.jsonl"
    thread = row["thread_id"]
    turn = row["turn_id"]
    if row["identity"] != {"thread_id": thread, "role": None, "parent_thread_id": None, "forked_from_id": None}:
        raise ValueError("trial did not record an independent SDK thread")
    log_sha256 = _verify_log(log, thread, prompt, answer, row["usage"], sdk_usage=row["sdk_usage"], turn_id=turn)
    effective = {key: context[key] for key in runner.CONTEXT_FIELDS}
    if (row["configured_context"] != effective or row["context"] != {**effective, "log_sha256": log_sha256}
            or read_context(log, thread) != row["context"]
            or initial_input_sha256(log, prompt, ISOLATED_WORKSPACE, log_sha256, recorded_posix=True)
            != context["initial_input_sha256"]):
        raise ValueError("archived SDK input or model context differs from registration")
    return {"session_log_sha256": log_sha256, "boundary_sha256": row["boundary_sha256"], "sources_sha256": sources_sha256}


def _observations(report, context, root, cases, answers, stage):
    rows = report["observations"]
    schedule = [("control", cases[0]), ("candidate", cases[0]), ("candidate", cases[1]), ("control", cases[1])]
    if not isinstance(rows, list) or len(rows) != len(schedule):
        raise ValueError(f"{stage} report does not contain the complete paired trials")
    totals = {method: {"trials": 0, "successes": 0, "observed_tokens": 0, "wall_seconds": 0.0}
              for method in runner.METHODS}
    evidence = []
    threads, turns = set(), set()
    for index, (row, (method, case)) in enumerate(zip(rows, schedule), start=1):
        name = case["id"]
        if (row["method"] != method or row["task_id"] != name or type(row["seed"]) is not int or row["seed"] != 0
                or row["status"] != "observed" or row["checkpoint"] != f"checkpoints/{index}.json"
                or row["thread_id"] in threads or row["turn_id"] in turns):
            raise ValueError(f"unexpected or repeated {stage} trial")
        threads.add(row["thread_id"])
        turns.add(row["turn_id"])
        answer = row["answer"]
        if (not isinstance(answer, dict) or set(answer) != {"choice"}
                or answer["choice"] not in runner.SCHEMA["properties"]["choice"]["enum"]):
            raise ValueError("trial answer does not match the registered scorer")
        success = answer["choice"] == answers[name]["choice"]
        if row["success"] is not success or row["provider_usage"]["output_limit"] != runner.METER_OUTPUT_LIMIT:
            raise ValueError("reported scoring or output limit differs from the registered trial")
        elapsed = row["wall_seconds"]
        if type(elapsed) not in (int, float) or not math.isfinite(elapsed) or elapsed <= 0:
            raise ValueError("trial elapsed time is unavailable")
        execution = _execution_record(row, context, root / "workspaces" / str(index), runner._request(case, method), answer)
        if any(record["session_log_sha256"] == execution["session_log_sha256"] for record in evidence):
            raise ValueError("trials share an archived SDK session")
        evidence.append(execution)
        total = totals[method]
        total["trials"] += 1
        total["successes"] += success
        total["observed_tokens"] += row["usage"]["total_tokens"]
        total["wall_seconds"] += elapsed
    reported_totals = {method: {key: value for key, value in total.items() if key != "successes"}
                       for method, total in totals.items()}
    if any(total["wall_seconds"] > runner.BUDGET["wall_seconds"] for total in totals.values()) or reported_totals != report["totals"]:
        raise ValueError(f"reported {stage} totals differ from the trials or their wall budget")
    return rows, totals, _digest(evidence)


def _reconcile(database, study_id, selection, context, directory, *, stage="selection", allow_recorded=False):
    """同じ報告書から集計、予約情報、照合済みの試行記録を返す。"""
    if stage not in ("selection", "confirmation"):
        raise ValueError("unknown study stage")
    if not _hash(study_id) or not isinstance(context, dict) or not context.get("isolation_image"):
        raise ValueError(f"audit requires a registered isolated {stage}")
    try:
        root = Path(directory).resolve(strict=True)
        raw = (root / "report.json").read_bytes()
        report = json.loads(raw)
        if (report["study_id"] != study_id or report.get("stage", "selection") != stage
                or report["status"] != "observed" or report["usage_complete"] is not False or report["eligible"] is not False):
            raise ValueError(f"audit requires an observed {stage} report awaiting independent evaluation")
        cases, answers = runner._validated(selection)
        confirmation_reserved = _registered_stage(database, study_id, cases, context, report, stage,
                                                    allow_recorded=allow_recorded)
        rows, totals, execution_sha256 = _observations(report, context, root, cases, answers, stage)
        arms = {method: f"{study_id}:{stage}:{method}" for method in runner.METHODS}
        backend = context["meter_backend"]
        provider = audit_provider(root / "provider.sqlite", study_id, arms, rows, model=context["model"],
                                  token_budget=runner.BUDGET["llm_tokens"], request_budget=runner.BUDGET["max_trials"],
                                  output_limit=runner.METER_OUTPUT_LIMIT, stage=stage, backend=backend)
        metering = {"backend": backend, "database": "provider.sqlite", "arms": arms,
                    "remaining": {method: summary["remaining"] for method, summary in provider.items()}}
        if report["metering"] != metering or any(summary["observed_tokens"] != totals[method]["observed_tokens"]
                                                or summary["requests"] != totals[method]["trials"]
                                                for method, summary in provider.items()):
            raise ValueError(f"provider totals differ from the isolated {stage} report")
        for method, summary in provider.items():
            totals[method]["remaining_reservable"] = summary["remaining"]
        summary = {"version": 1, "study_id": study_id, "stage": stage, "report_sha256": hashlib.sha256(raw).hexdigest(),
                   "context_sha256": _digest(context), "execution_sha256": execution_sha256,
                   "recorded_meter_backend": backend, "totals": totals,
                   "candidate_gain": totals["candidate"]["successes"] - totals["control"]["successes"],
                   "status": "reconciled", "usage_complete": False, "eligible": False,
                   "confirmation_reserved": confirmation_reserved}
        if backend == "openai":
            summary["provider_http_trace_sha256"] = {method: arm["http_trace_sha256"] for method, arm in provider.items()}
        return summary, report["reservation"], rows
    except (OSError, sqlite3.Error, KeyError, IndexError, TypeError) as exc:
        raise ValueError("selection audit evidence could not be read") from exc


def audit_selection(database, study_id, selection, context, directory, *, stage="selection"):
    """未完了段階の証拠を再照合し、保護された本文を含まない集計を返す。"""
    summary, _, _ = _reconcile(database, study_id, selection, context, directory, stage=stage)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database")
    parser.add_argument("study_id")
    parser.add_argument("cases")
    parser.add_argument("context")
    parser.add_argument("directory")
    parser.add_argument("--stage", choices=("selection", "confirmation"), default="selection")
    args = parser.parse_args()
    try:
        result = audit_selection(args.database, args.study_id, _read(args.cases), _read(args.context), args.directory,
                                 stage=args.stage)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{args.stage} audit failed: {exc}\n")
    print(_json(result))


if __name__ == "__main__":
    main()
