"""Codexの役割と隔離学習を、合成データの1試行で接続する。"""

import argparse
import hashlib
import json
from pathlib import Path
import tempfile

from openai_codex import Codex, CodexConfig, Sandbox

from orchestrator.budget import Budget
from orchestrator.isolated_toy import run as train
from orchestrator.sdk_probe import RESTRICTED_CONFIG, run_turn, verify_mcp_scope, verify_thread_identity
from registry.artifacts import store_file
from registry.store import Registry


TRIAL = "agent-synthetic-v1"
PLAN_SCHEMA = {"type": "object", "properties": {"transform": {"type": "string", "enum": ["identity", "invert"]},
                                                "hypothesis": {"type": "string"}},
               "required": ["transform", "hypothesis"], "additionalProperties": False}
REPORT_SCHEMA = {"type": "object", "properties": {"comparison": {"type": "string", "enum": ["better", "equal", "worse"]},
                                                  "comment": {"type": "string"}},
                 "required": ["comparison", "comment"], "additionalProperties": False}


def _attempt(registry, name):
    try:
        return registry.get_attempt(name)
    except ValueError:
        return None


def _roles(codex, parent_id, items, expected):
    starts = [item for item in items if item.get("type") == "subAgentActivity" and item.get("kind") == "started"]
    completions = {item["agentThreadId"] for item in items if item.get("type") == "subAgentActivity" and item.get("kind") == "completed"}
    roles = {item["agentPath"].rsplit("/", 1)[-1]: item["agentThreadId"] for item in starts}
    if len(starts) != len(expected) or set(roles) != set(expected) or len(set(roles.values())) != len(expected):
        raise ValueError("actual child roles do not match the requested roles")
    if not set(roles.values()).issubset(completions):
        raise ValueError("child role did not complete")
    return {role: verify_thread_identity(codex, thread_id, role, parent_id) for role, thread_id in roles.items()}


def _response(result, schema):
    if result.status.value != "completed" or result.final_response is None:
        raise ValueError("SDK turn did not complete")
    value = json.loads(result.final_response)
    if not isinstance(value, dict) or set(value) != set(schema["required"]):
        raise ValueError("SDK response has incorrect fields")
    for name, spec in schema["properties"].items():
        if not isinstance(value[name], str) or not value[name].strip() or len(value[name]) > 4000:
            raise ValueError("SDK response contains invalid text")
        if "enum" in spec and value[name] not in spec["enum"]:
            raise ValueError("SDK response contains unsupported choice")
    return value


def _stage(registry, codex, cwd, name, prompt, schema, roles, parent_id=None):
    request = {"prompt": prompt, "schema": schema, "roles": sorted(roles), "parent_id": parent_id}
    request_sha256 = hashlib.sha256(json.dumps(request, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    previous = _attempt(registry, name)
    if previous and previous["status"] == "succeeded":
        if previous["result"].get("request_sha256") != request_sha256:
            raise ValueError("SDK stage request differs from stored result")
        return previous["result"]
    if previous and previous["status"] != "reserved":
        raise RuntimeError(f"SDK stage {name} is unresolved; no automatic retry")
    if previous:
        thread_id = previous["external_job_id"].split(":", 1)[1]
        thread = codex.thread_resume(thread_id, cwd=cwd, sandbox=Sandbox.read_only)
    elif parent_id:
        thread = codex.thread_resume(parent_id, cwd=cwd, sandbox=Sandbox.read_only)
    else:
        thread = codex.thread_start(cwd=cwd, sandbox=Sandbox.read_only)
    if parent_id and thread.id != parent_id:
        raise ValueError("resumed a different parent")
    scope = verify_mcp_scope(codex, thread)
    job_id = name + ":" + thread.id
    registry.reserve_attempt(name, name, TRIAL, name, job_id)
    if not registry.start_attempt(name, job_id):
        raise RuntimeError(f"SDK stage {name} is already running")
    result = run_turn(thread, prompt, output_schema=schema)
    value = _response(result, schema)
    items = [item.model_dump(mode="json", by_alias=True) for item in result.items]
    identities = _roles(codex, thread.id, items, roles) if roles else {}
    if not roles:
        verify_thread_identity(codex, thread.id, None, None)
    record = {"thread_id": thread.id, "request_sha256": request_sha256, "response": value, "roles": identities, "mcp": scope,
              "parent_usage": result.usage.model_dump(mode="json") if result.usage else None,
              "child_usage": None, "items": items}
    registry.finish_attempt(name, "succeeded", record)
    return record


def _comparison(metrics):
    difference = metrics["mean_difference"]
    return "better" if difference > 1e-12 else "worse" if difference < -1e-12 else "equal"


def run(directory, image_id):
    root = Path(directory).resolve()
    root.mkdir(parents=True, exist_ok=True)
    source = Path(__file__).resolve().parent.parent
    code = hashlib.sha256()
    for name in ("orchestrator/agent_toy.py", "orchestrator/sdk_probe.py", "orchestrator/isolated_toy.py",
                 ".codex/agents/researcher.toml", ".codex/agents/builder.toml", ".codex/agents/evaluator.toml", "requirements.lock"):
        code.update(name.encode("utf-8") + b"\0" + hashlib.sha256((source / name).read_bytes()).digest())
    registry = Registry(root / "registry.sqlite")
    try:
        budget = Budget(registry)
        budget.configure(TRIAL, {"llm_tokens": 150000})
        registry.register_trial(TRIAL, {"synthetic": True, "image": image_id, "code_sha256": code.hexdigest()})
        state = registry.get_trial(TRIAL)["state"]
        if state == "succeeded":
            if not registry.verify_artifact("agent-metrics"):
                raise RuntimeError("metrics artifact is missing or changed")
            plan = registry.get_attempt("plan")["result"]
            metrics = train(root / "training", image_id, plan["response"]["transform"])
            if json.loads(Path(registry.get_artifact("agent-metrics")["path"]).read_text(encoding="utf-8")) != metrics:
                raise RuntimeError("training metrics do not match agent trial")
            return {"plan": plan["response"], "metrics": metrics,
                    "analysis": registry.get_attempt("analysis")["result"]["response"],
                    "review": registry.get_attempt("review")["result"]["response"]}
        if state not in ("planned", "running"):
            raise RuntimeError(f"trial cannot be restarted: {state}")
        budget.reserve(TRIAL, "agent-budget", {"llm_tokens": 150000})
        if state == "planned":
            registry.transition(TRIAL, "agent-started", "running", {})
        with Codex(CodexConfig(cwd=str(source), config_overrides=RESTRICTED_CONFIG)) as codex:
            plan = _stage(registry, codex, str(source), "plan",
                "This is an entirely synthetic ML test. Spawn the configured native researcher and builder subagents, "
                "named researcher and builder. Ask the researcher to propose one of identity or invert applied to "
                "the baseline predictions, and the builder to check that it is one of those two choices. Wait for both. "
                "Return their chosen transform and a short hypothesis in the required schema. Do not access files or network.",
                PLAN_SCHEMA, {"researcher", "builder"})
            metrics = train(root / "training", image_id, plan["response"]["transform"])
            with tempfile.TemporaryDirectory(dir=root) as temporary:
                metrics_path = Path(temporary) / "metrics.json"
                metrics_path.write_text(json.dumps(metrics, sort_keys=True, allow_nan=False), encoding="utf-8")
                artifact = store_file(metrics_path, root / "artifacts")
                registry.register_artifact("agent-metrics", TRIAL, "metrics", artifact["path"], "research")
            evidence = json.dumps({"transform": plan["response"]["transform"], "metrics": metrics}, sort_keys=True)
            analysis = _stage(registry, codex, str(source), "analysis",
                "Spawn the configured native evaluator subagent named evaluator and wait for it. Interpret only this "
                "official synthetic metrics JSON. Compare mean_difference with zero: positive is better, negative is "
                "worse, zero is equal. Return comparison and a short comment in the required schema. "
                "Do not access files or network. Evidence: " + evidence,
                REPORT_SCHEMA, {"evaluator"}, parent_id=plan["thread_id"])
            if analysis["response"]["comparison"] != _comparison(metrics):
                raise ValueError("analysis comparison disagrees with fixed metrics")
            review = _stage(registry, codex, str(source), "review",
                "Independently inspect this synthetic metrics JSON without using prior conversations. Compare "
                "mean_difference with zero: positive is better, negative is worse, zero is equal. Return comparison "
                "and a short comment in the required schema; note any limitation. Do not access files or network. Evidence: " + evidence,
                REPORT_SCHEMA, set())
            used_threads = {plan["thread_id"]} | {item["thread_id"] for item in plan["roles"].values()} | {item["thread_id"] for item in analysis["roles"].values()}
            if review["thread_id"] in used_threads or review["response"]["comparison"] != _comparison(metrics):
                raise ValueError("review is not independent or disagrees with fixed metrics")
        budget.settle("agent-budget", {"llm_tokens": None})
        registry.transition(TRIAL, "agent-completed", "succeeded", {"metrics_artifact": "agent-metrics"})
        return {"plan": plan["response"], "metrics": metrics, "analysis": analysis["response"], "review": review["response"]}
    finally:
        registry.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    parser.add_argument("image_id")
    args = parser.parse_args()
    print(json.dumps(run(args.directory, args.image_id), ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
