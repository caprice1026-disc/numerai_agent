"""隔離Builderが作る合成候補をrunnerと固定scorerへ渡す。"""

import argparse
import hashlib
import json
from pathlib import Path
import stat
import tempfile

import pandas as pd

from evaluation.scorer import score
from evaluation.split import split_fold
from orchestrator.agent_toy import REPORT_SCHEMA, _attempt, _comparison, _response, _roles
from orchestrator.budget import Budget
from orchestrator.builder_candidate import validate_candidate
from orchestrator.container_runner import execute
from orchestrator.isolated_toy import _put
from orchestrator.sdk_probe import run_turn, verify_thread_identity
from orchestrator.toy_campaign import _synthetic
from orchestrator.thread_usage import observe_stages
from orchestrator.windows_research_sandbox import resume_synthetic_test_session, synthetic_test_session, verify_staged
from registry.artifacts import store_file
from registry.store import Registry


ROOT = Path(__file__).resolve().parent.parent
TRIAL = "builder-synthetic-v1"
LLM_BUDGET = 500000
NATIVE_STAGE_LIMIT = 100000
ARTIFACTS = ("builder-source", "builder-baseline-model", "builder-candidate-model",
             "builder-baseline-predictions", "builder-candidate-predictions", "builder-metrics")
PLAN_SCHEMA = {"type": "object", "properties": {"hypothesis": {"type": "string"}, "filename": {"type": "string"},
                                                  "num_leaves": {"type": "string", "enum": ["7", "31"]}},
               "required": ["hypothesis", "filename", "num_leaves"], "additionalProperties": False}
PLAN_PROMPT = (
    "This is a synthetic ML experiment. Spawn researcher and builder native subagents, named researcher and builder. "
    "Ask researcher to propose num_leaves=7 or num_leaves=31 to compare against the baseline 15. "
    "Ask builder to create exactly one file candidate.py in this workspace. Its entire Python content must be a single "
    "undecorated zero-argument function named model_parameters with a single return statement returning a literal "
    "dictionary containing only num_leaves, with the researcher-selected integer. Do not create other files or alter "
    "the provided inputs. Wait for both agents and return the filename candidate.py, hypothesis, and selected "
    "num_leaves as the string 7 or 31 in the required schema."
)


def _code_hash():
    paths = ("orchestrator/builder_loop.py", "orchestrator/builder_candidate.py", "orchestrator/builder_worker.py",
             "orchestrator/windows_research_sandbox.py", "orchestrator/isolated_toy.py", "orchestrator/isolated_toy_worker.py",
             "orchestrator/container_runner.py", "orchestrator/sdk_probe.py", "orchestrator/agent_toy.py",
             "orchestrator/budget.py", "orchestrator/thread_usage.py", "orchestrator/toy_campaign.py", "models/baseline.py",
             "evaluation/split.py", "evaluation/scorer.py", "registry/store.py", "registry/artifacts.py", "requirements.lock",
             ".codex/agents/researcher.toml", ".codex/agents/builder.toml", ".codex/agents/evaluator.toml")
    digest = hashlib.sha256()
    for name in paths:
        digest.update(name.encode() + b"\0" + hashlib.sha256((ROOT / name).read_bytes()).digest())
    return digest.hexdigest()


def _sdk_result(codex, thread, result, schema, roles):
    response = _response(result, schema)
    items = [item.model_dump(mode="json", by_alias=True) for item in result.items]
    identities = _roles(codex, thread.id, items, roles) if roles else {}
    if not roles:
        verify_thread_identity(codex, thread.id, None, None)
    return {"thread_id": thread.id, "response": response, "roles": identities, "items": items,
            "parent_usage": result.usage.model_dump(mode="json") if result.usage else None, "child_usage": None}


def _begin(registry, name, thread_id):
    job = name + ":" + thread_id
    registry.reserve_attempt(name, name, TRIAL, name, job)
    if not registry.start_attempt(name, job):
        raise RuntimeError(f"SDK stage {name} is unresolved; no automatic retry")


def _request_hash(prompt, schema, roles):
    request = {"prompt": prompt, "schema": schema, "roles": sorted(roles)}
    return hashlib.sha256(json.dumps(request, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _sdk_stage(registry, codex, thread, name, prompt, schema, roles, native_limit=None):
    digest = _request_hash(prompt, schema, roles)
    prior = _attempt(registry, name)
    if prior is not None:
        if prior["status"] == "succeeded" and prior["result"].get("request_sha256") == digest:
            return prior["result"]
        raise RuntimeError(f"SDK stage {name} is unresolved or its request changed")
    _begin(registry, name, thread.id)
    result = run_turn(thread, prompt, output_schema=schema)
    record = _sdk_result(codex, thread, result, schema, roles)
    record["request_sha256"] = digest
    record["native_limit"] = native_limit
    registry.finish_attempt(name, "succeeded", record)
    return record


def _build(registry, root, native_limit):
    prior = _attempt(registry, "build")
    if prior is not None:
        if prior["status"] != "succeeded" or not registry.verify_artifact("builder-source"):
            raise RuntimeError("Builder request is unresolved or its source is missing")
        return prior["result"]
    workspaces = root / "workspaces"
    workspaces.mkdir(exist_ok=True)
    files = {f".codex/agents/{role}.toml": (ROOT / f".codex/agents/{role}.toml").read_bytes()
             for role in ("researcher", "builder", "evaluator")}
    with synthetic_test_session(workspaces, files, native_limit=native_limit) as (codex, thread, workspace, manifest):
        _begin(registry, "build", thread.id)
        result = run_turn(thread, PLAN_PROMPT, output_schema=PLAN_SCHEMA)
        record = _sdk_result(codex, thread, result, PLAN_SCHEMA, {"researcher", "builder"})
        if record["response"]["filename"] != "candidate.py":
            raise ValueError("Builder returned an unexpected filename")
        candidate = workspace / "candidate.py"
        info = candidate.lstat()
        if (not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode) or info.st_nlink != 1 or info.st_size > 4096
                or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)):
            raise ValueError("Builder output is not an independent regular file")
        source = candidate.read_bytes()
        settings = validate_candidate(source)
        if str(settings["num_leaves"]) != record["response"]["num_leaves"]:
            raise ValueError("Builder code does not match the reported experiment")
        frozen_manifest = dict(manifest)
        frozen_manifest["candidate.py"] = hashlib.sha256(source).hexdigest()
        verify_staged(workspace, frozen_manifest)
        artifact = store_file(candidate, root / "artifacts")
        if artifact["sha256"] != frozen_manifest["candidate.py"]:
            raise ValueError("Builder output changed while freezing")
        registry.register_artifact("builder-source", TRIAL, "source", artifact["path"], "research")
        record.update({"workspace": str(workspace), "manifest": frozen_manifest, "settings": settings, "native_limit": native_limit,
                       "source_sha256": artifact["sha256"], "request_sha256": _request_hash(PLAN_PROMPT, PLAN_SCHEMA, {"researcher", "builder"})})
        registry.finish_attempt("build", "succeeded", record)
        return record


def _job(registry, root, image_id, name, files, command):
    inputs, outputs = root / (name + "-input"), root / (name + "-output")
    inputs.mkdir(exist_ok=True)
    outputs.mkdir(exist_ok=True)
    if inputs.is_symlink() or outputs.is_symlink():
        raise ValueError("job directories cannot be symbolic links")
    for filename, content in files.items():
        _put(inputs / filename, content)
    if {path.name for path in inputs.iterdir()} != set(files):
        raise ValueError("unexpected input in training job")
    suffix = hashlib.sha256(str(root).encode()).hexdigest()[:20]
    registry.reserve_attempt(name, name, TRIAL, name, f"numerai-builder-{name}-{suffix}")
    result = execute(registry, name, image_id, inputs, outputs, command, 1, 1024, 120, trusted_image_ids=[image_id])
    if result["exit_code"] != 0 or result["timed_out"]:
        raise RuntimeError(f"{name} job failed; inspect the attempt")
    return outputs


def _artifacts(registry, root, files):
    for artifact_id, kind, path in files:
        artifact = store_file(path, root / "artifacts")
        registry.register_artifact(artifact_id, TRIAL, kind, artifact["path"], "research")


def _observe_budget(registry, stages):
    observed = observe_stages(registry, stages)
    if observed["remaining"]["llm_tokens"] < 0:
        registry.transition(TRIAL, "builder-budget-exceeded", "failed",
                            {"observed_tokens": observed["observed_tokens"], "evidence_sha256": observed["evidence_sha256"]})
        raise RuntimeError("observed LLM token use exceeds the campaign budget")
    return observed


def _next_native_limit(registry, observed_tokens):
    remaining = LLM_BUDGET - observed_tokens
    if remaining < 2:
        registry.transition(TRIAL, "builder-budget-no-capacity", "failed", {"observed_tokens": observed_tokens})
        raise RuntimeError("insufficient observed LLM budget for another stage")
    return min(NATIVE_STAGE_LIMIT, remaining)


def run(directory, image_id):
    root = Path(directory).resolve()
    root.mkdir(parents=True, exist_ok=True)
    registry = Registry(root / "registry.sqlite")
    try:
        budget = Budget(registry)
        budget.configure(TRIAL, {"jobs": 2, "wall_seconds": 240, "llm_tokens": LLM_BUDGET})
        registry.register_trial(TRIAL, {"synthetic": True, "image": image_id, "code_sha256": _code_hash()})
        state = registry.get_trial(TRIAL)["state"]
        if state == "succeeded":
            if not all(registry.verify_artifact(name) for name in ARTIFACTS):
                raise RuntimeError("cached artifact is missing or changed")
            return {"build": registry.get_attempt("build")["result"]["response"],
                    "settings": registry.get_attempt("build")["result"]["settings"],
                    "metrics": json.loads(Path(registry.get_artifact("builder-metrics")["path"]).read_text(encoding="utf-8")),
                    "analysis": registry.get_attempt("analysis")["result"]["response"],
                    "review": registry.get_attempt("review")["result"]["response"]}
        if state not in ("planned", "running"):
            raise RuntimeError(f"trial cannot be restarted: {state}")
        budget.reserve(TRIAL, "builder-budget", {"jobs": 2, "wall_seconds": 240, "llm_tokens": LLM_BUDGET})
        if state == "planned":
            registry.transition(TRIAL, "builder-started", "running", {})
        build = _build(registry, root, min(NATIVE_STAGE_LIMIT, LLM_BUDGET))
        existing_stages = [build]
        missing = False
        for name in ("analysis", "review"):
            attempt = _attempt(registry, name)
            if attempt is None:
                missing = True
            elif missing or attempt["status"] != "succeeded" or not isinstance(attempt["result"], dict):
                raise RuntimeError(f"SDK stage {name} is unresolved; no automatic retry")
            else:
                existing_stages.append(attempt["result"])
        observation = _observe_budget(registry, existing_stages)
        if len(existing_stages) < 3:
            _next_native_limit(registry, observation["observed_tokens"])
        source = Path(registry.get_artifact("builder-source")["path"]).read_bytes()
        if hashlib.sha256(source).hexdigest() != build["source_sha256"] or validate_candidate(source) != build["settings"]:
            raise ValueError("frozen candidate does not match the Builder record")
        training, validation, _ = split_fold(_synthetic(), "2020-01-03", "2020-01-04", "2020-01-04", "target_jupiter_60")
        keys, features = ["date", "numerai_ticker"], ["feature_a", "feature_b"]
        common = {"training.csv": training[keys + features + ["target_jupiter_60"]].to_csv(index=False).encode(),
                  "validation.csv": validation[keys + features].to_csv(index=False).encode(),
                  "baseline.py": (ROOT / "models/baseline.py").read_bytes()}
        baseline = _job(registry, root, image_id, "baseline", {**common, "worker.py": (ROOT / "orchestrator/isolated_toy_worker.py").read_bytes()},
                        ["python", "/input/worker.py"])
        candidate = _job(registry, root, image_id, "candidate", {**common, "candidate.py": source,
                         "builder_candidate.py": (ROOT / "orchestrator/builder_candidate.py").read_bytes(),
                         "worker.py": (ROOT / "orchestrator/builder_worker.py").read_bytes()},
                         ["python", "/input/worker.py", build["source_sha256"]])
        baseline_frame = pd.read_csv(baseline / "predictions.csv")
        candidate_frame = pd.read_csv(candidate / "predictions.csv")
        for frame in (baseline_frame, candidate_frame):
            frame["date"] = pd.to_datetime(frame["date"], utc=True, errors="raise")
        targets = validation[keys + ["target_jupiter_60"]].rename(columns={"target_jupiter_60": "target"})
        metrics = score(targets, candidate_frame, baseline_frame, "toy-corr-v1")
        with tempfile.TemporaryDirectory(dir=root) as temporary:
            metrics_path = Path(temporary) / "metrics.json"
            metrics_path.write_text(json.dumps(metrics, sort_keys=True, allow_nan=False), encoding="utf-8")
            _artifacts(registry, root, [("builder-baseline-model", "model", baseline / "model.txt"),
                ("builder-candidate-model", "model", candidate / "model.txt"),
                ("builder-baseline-predictions", "predictions", baseline / "predictions.csv"),
                ("builder-candidate-predictions", "predictions", candidate / "predictions.csv"),
                ("builder-metrics", "metrics", metrics_path)])
        evidence = json.dumps({"hypothesis": build["response"]["hypothesis"], "settings": build["settings"],
                               "source_sha256": build["source_sha256"], "metrics": metrics}, sort_keys=True)
        analysis_prompt = ("Spawn the configured native evaluator subagent named evaluator and wait for it. Interpret "
                           "only this official synthetic metrics JSON. Compare mean_difference with zero: positive is "
                           "better, negative is worse, zero is equal. Return comparison and comment. "
                           "Do not access other files or network. Evidence: " + evidence)
        review_prompt = ("Independently inspect this synthetic metrics JSON without prior conversation. Compare "
                         "mean_difference with zero: positive is better, negative is worse, zero is equal. Return "
                         "comparison and a short comment noting limitations. Do not access other files or network. Evidence: " + evidence)
        analysis_attempt = _attempt(registry, "analysis")
        if analysis_attempt is None:
            native_limit = _next_native_limit(registry, observation["observed_tokens"])
            with resume_synthetic_test_session(build["workspace"], build["manifest"], build["thread_id"],
                                               native_limit=native_limit) as (codex, thread, _, _):
                analysis = _sdk_stage(registry, codex, thread, "analysis", analysis_prompt, REPORT_SCHEMA,
                                      {"evaluator"}, native_limit=native_limit)
        else:
            analysis = analysis_attempt["result"]
            if analysis is None or analysis.get("request_sha256") != _request_hash(analysis_prompt, REPORT_SCHEMA, {"evaluator"}):
                raise RuntimeError("analysis is unresolved or request changed")
        if analysis["response"]["comparison"] != _comparison(metrics):
            raise ValueError("analysis disagrees with fixed metrics")
        observation = _observe_budget(registry, [build, analysis])
        review_attempt = _attempt(registry, "review")
        if review_attempt is None:
            native_limit = _next_native_limit(registry, observation["observed_tokens"])
            with resume_synthetic_test_session(build["workspace"], build["manifest"], native_limit=native_limit) as (codex, reviewer, _, _):
                used = {build["thread_id"]} | {x["thread_id"] for x in build["roles"].values()} | {x["thread_id"] for x in analysis["roles"].values()}
                if reviewer.id in used:
                    raise ValueError("reviewer is not a distinct thread")
                review = _sdk_stage(registry, codex, reviewer, "review", review_prompt, REPORT_SCHEMA, set(), native_limit=native_limit)
        else:
            review = review_attempt["result"]
            if review is None or review.get("request_sha256") != _request_hash(review_prompt, REPORT_SCHEMA, set()):
                raise RuntimeError("review is unresolved or request changed")
        if analysis["response"]["comparison"] != _comparison(metrics) or review["response"]["comparison"] != _comparison(metrics):
            raise ValueError("agent comparison disagrees with fixed metrics")
        _observe_budget(registry, [build, analysis, review])
        budget.settle("builder-budget", {"jobs": 2, "wall_seconds": None, "llm_tokens": None})
        registry.transition(TRIAL, "builder-completed", "succeeded", {"metrics_artifact": "builder-metrics"})
        return {"build": build["response"], "settings": build["settings"], "metrics": metrics,
                "analysis": analysis["response"], "review": review["response"]}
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
