"""固定した条件と有限予算で研究手順の結果を比較する。"""

import hashlib
import json


CONDITION_KEYS = {"model", "data", "llm", "memory", "skills", "environment", "scorer", "operations", "suite"}
BUDGET_KEYS = {"llm_tokens", "wall_seconds", "max_trials"}


def _hash(value):
    return isinstance(value, str) and len(value) == 64 and all(character in "0123456789abcdef" for character in value)


def suite_hash(suite):
    required = {"task_ids", "seeds", "data_sha256", "model_holdout_sha256", "exposure_history_sha256"}
    if not isinstance(suite, dict) or set(suite) != required:
        raise ValueError("invalid suite fields")
    tasks, seeds = suite["task_ids"], suite["seeds"]
    if (not isinstance(tasks, list) or not tasks or any(not isinstance(item, str) or not item.strip() for item in tasks)
            or len(set(tasks)) != len(tasks)):
        raise ValueError("task IDs must be non-empty and unique")
    if (not isinstance(seeds, list) or not seeds or any(type(seed) is not int or seed < 0 for seed in seeds)
            or len(set(seeds)) != len(seeds)):
        raise ValueError("seeds must be non-negative and unique")
    if not all(_hash(suite[name]) for name in ("data_sha256", "model_holdout_sha256", "exposure_history_sha256")):
        raise ValueError("suite references must be SHA-256 hashes")
    if suite["data_sha256"] == suite["model_holdout_sha256"]:
        raise ValueError("suite data must differ from model holdout")
    encoded = json.dumps(suite, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def compare(suite, control, candidate):
    expected_suite = suite_hash(suite)
    for arm in (control, candidate):
        if not isinstance(arm, dict) or set(arm) != {"method_sha256", "conditions", "budget", "observations"}:
            raise ValueError("invalid arm fields")
        if not _hash(arm["method_sha256"]):
            raise ValueError("method must be frozen by SHA-256")
        conditions = arm["conditions"]
        if not isinstance(conditions, dict) or set(conditions) != CONDITION_KEYS or not all(_hash(value) for value in conditions.values()):
            raise ValueError("invalid fixed conditions")
        if conditions["suite"] != expected_suite or conditions["data"] != suite["data_sha256"]:
            raise ValueError("arm does not match the fixed suite")
        budget = arm["budget"]
        if (not isinstance(budget, dict) or set(budget) != BUDGET_KEYS
                or any(type(value) is not int or value <= 0 for value in budget.values())):
            raise ValueError("budget must contain finite positive integer limits")
    if control["conditions"] != candidate["conditions"] or control["budget"] != candidate["budget"]:
        raise ValueError("comparison conditions or budgets differ")

    expected = {(task, seed) for task in suite["task_ids"] for seed in suite["seeds"]}
    summaries = []
    paired = []
    for arm in (control, candidate):
        observations = arm["observations"]
        if not isinstance(observations, list):
            raise ValueError("observations must be a list")
        records = {}
        totals = {"llm_tokens": 0, "wall_seconds": 0, "max_trials": 0}
        for observation in observations:
            fields = {"task_id", "seed", "success", "constraint_violation", "usage_complete", "llm_tokens", "wall_seconds", "trials"}
            if not isinstance(observation, dict) or set(observation) != fields:
                raise ValueError("invalid observation fields")
            if not isinstance(observation["task_id"], str) or type(observation["seed"]) is not int:
                raise ValueError("invalid task ID or seed")
            key = (observation["task_id"], observation["seed"])
            if key not in expected or key in records:
                raise ValueError("unexpected or duplicate task and seed")
            if type(observation["success"]) is not bool or type(observation["constraint_violation"]) is not bool or observation["usage_complete"] is not True:
                raise ValueError("outcome or usage is missing")
            for name in ("llm_tokens", "wall_seconds", "trials"):
                value = observation[name]
                if type(value) is not int or value < 0 or (name == "trials" and value == 0):
                    raise ValueError("usage must be known and non-negative")
            totals["llm_tokens"] += observation["llm_tokens"]
            totals["wall_seconds"] += observation["wall_seconds"]
            totals["max_trials"] += observation["trials"]
            records[key] = observation
        if set(records) != expected:
            raise ValueError("missing task and seed observations")
        if any(totals[name] > arm["budget"][name] for name in totals):
            raise ValueError("arm exceeded its total budget")
        violations = sum(item["constraint_violation"] for item in records.values())
        summaries.append({"method_sha256": arm["method_sha256"], "success_count": sum(item["success"] for item in records.values()),
                          "constraint_violations": violations, "constraint_clean": violations == 0,
                          "eligible": False, "usage": totals})
        paired.append(records)
    details = [{"task_id": task, "seed": seed, "control": paired[0][(task, seed)].copy(),
                "candidate": paired[1][(task, seed)].copy()} for task, seed in sorted(expected)]
    return {"suite_sha256": expected_suite, "control": summaries[0], "candidate": summaries[1], "paired": details,
            "eligibility_reason": "condition, data separation and usage evidence are not independently verified"}
