"""保存済みの研究比較の勝者を記録する。"""

import argparse
from contextlib import closing
from datetime import date
import hashlib
import json
import math
from pathlib import Path

from orchestrator.prospective_research_models import verified_models
from registry.model_selections import ModelSelections
from registry.store import Registry, _json


def _finite(value):
    return type(value) in (int, float) and -math.inf < value < math.inf


def _comparison(metrics, validation_rows):
    if not isinstance(metrics, dict) or metrics.get("spec_version") != "real-exposed-corr-v1":
        raise ValueError("unexpected research comparison scorer")
    mean, daily = metrics.get("mean_difference"), metrics.get("daily")
    if not _finite(mean) or not isinstance(daily, list) or not daily:
        raise ValueError("invalid paired research metrics")
    previous_day, rows = date.min, 0
    for row in daily:
        try:
            day = date.fromisoformat(row["date"])
            if day.isoformat() != row["date"] or day <= previous_day:
                raise ValueError
            count = row["count"]
            values = [row[key] for key in ("candidate", "baseline", "difference")]
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("invalid daily paired research metrics") from exc
        if (type(count) is not int or count < 2 or not all(map(_finite, values))
                or values[0] - values[1] != values[2]):
            raise ValueError("invalid daily paired research metrics")
        previous_day, rows = day, rows + count
    if rows != validation_rows or not math.isclose(mean, math.fsum(row["difference"] for row in daily) / len(daily),
                                                   rel_tol=1e-12, abs_tol=1e-15):
        raise ValueError("paired research metrics do not match the daily results")
    return mean, len(daily)


def record_research_winner(selections, campaign_id, comparison_directory, image_id, event_id, expected_previous=None):
    """照合済みの比較について、平均差が正なら候補を選ぶ。"""
    directory = Path(comparison_directory).resolve(strict=True)
    provenance = verified_models(directory, image_id)["provenance"]
    fields = ("trial_id", "model_sha256", "report_sha256")
    baseline, candidate = ({field: provenance[arm][field] for field in fields} for arm in ("baseline", "candidate"))
    report_bytes = (directory / "report.json").read_bytes()
    if hashlib.sha256(report_bytes).hexdigest() != candidate["report_sha256"]:
        raise ValueError("research comparison report differs from verified provenance")
    report = json.loads(report_bytes)
    qualification = provenance["qualification"]
    if not isinstance(report, dict) or report.get("qualification") != qualification:
        raise ValueError("research comparison report qualification differs")
    mean, days = _comparison(report.get("metrics"), provenance["validation_rows"])
    winner, selected = ("candidate", candidate) if mean > 0 else ("baseline", baseline)
    evidence = {"trial_id": selected["trial_id"], "model_sha256": selected["model_sha256"], "winner": winner,
                "comparison_report_sha256": candidate["report_sha256"], "image_id": image_id,
                "qualification": qualification, "mean_difference": mean, "days": days,
                "baseline": baseline, "candidate": candidate}

    connection = selections.connection
    connection.execute("BEGIN IMMEDIATE")
    with connection:
        return selections._append("research_winner", campaign_id, event_id, expected_previous, evidence)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("selection_db")
    parser.add_argument("campaign_id")
    parser.add_argument("comparison_directory")
    parser.add_argument("image_id")
    parser.add_argument("event_id")
    parser.add_argument("--expected-previous")
    args = parser.parse_args()
    try:
        with closing(Registry(args.selection_db)) as registry:
            event = record_research_winner(ModelSelections(registry), args.campaign_id, args.comparison_directory,
                                           args.image_id, args.event_id, args.expected_previous)
    except (ValueError, OSError) as exc:
        parser.exit(1, f"{exc}\n")
    print(_json(event))


if __name__ == "__main__":
    main()
