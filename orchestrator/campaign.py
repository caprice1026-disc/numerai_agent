"""研究開始前にキャンペーン設定の欠落と無制限値を拒否する。"""

import argparse
from datetime import date
import json
from pathlib import Path


IDENTIFIERS = (
    "dataset_snapshot", "target", "feature_set", "split_version", "scorer_version",
    "baseline_version", "runtime_version", "model_change_scope",
)
BUDGETS = (
    "cpu_cores", "ram_mb", "max_trials", "wall_clock_seconds", "llm_tokens",
    "concurrent_jobs", "max_repairs", "holdout_queries", "baseline_seconds",
)


def validate_campaign(config):
    if not isinstance(config, dict):
        raise ValueError("campaign must be an object")
    errors = []
    for name in IDENTIFIERS:
        value = config.get(name)
        if not isinstance(value, str) or not value.strip():
            errors.append(f"{name} must be a non-empty string")

    seed = config.get("seed")
    if type(seed) is not int or seed < 0:
        errors.append("seed must be a non-negative integer")

    dates = []
    for name in ("start_date", "end_date"):
        try:
            value = config[name]
            parsed = date.fromisoformat(value)
            if parsed.isoformat() != value:
                raise ValueError
            dates.append(parsed)
        except (KeyError, TypeError, ValueError):
            errors.append(f"{name} must be an ISO date (YYYY-MM-DD)")
    if len(dates) == 2 and dates[0] >= dates[1]:
        errors.append("start_date must precede end_date")

    budget = config.get("budget")
    if not isinstance(budget, dict):
        errors.append("budget must be an object")
        budget = {}
    for name in BUDGETS:
        value = budget.get(name)
        minimum = 0 if name in ("max_repairs", "holdout_queries") else 1
        if type(value) is not int or value < minimum:
            errors.append(f"budget.{name} must be an integer >= {minimum}")
    if type(budget.get("concurrent_jobs")) is int and budget["concurrent_jobs"] != 1:
        errors.append("budget.concurrent_jobs must be 1 for the initial campaign")
    if errors:
        raise ValueError("\n".join(errors))
    return config


def reject_nonfinite(value):
    raise ValueError(f"invalid JSON number: {value}")


def load_campaign(path):
    try:
        with Path(path).open(encoding="utf-8") as stream:
            config = json.load(stream, parse_constant=reject_nonfinite)
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(str(exc)) from exc
    return validate_campaign(config)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", help="campaign JSON file")
    args = parser.parse_args()
    try:
        load_campaign(args.path)
    except ValueError as exc:
        parser.exit(1, f"Invalid campaign:\n{exc}\n")
    print("Campaign configuration is valid")


if __name__ == "__main__":
    main()
