"""固定SDKの保存済み親子threadから観測token数の下限を集計する。"""

import argparse
import hashlib
import json
import os
from pathlib import Path

from openai_codex import Codex, CodexConfig

from orchestrator.budget import Budget
from orchestrator.sdk_probe import RESTRICTED_CONFIG
from registry.store import Registry


USAGE_FIELDS = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens", "total_tokens")
SDK_FIELDS = (*USAGE_FIELDS, "cache_write_input_tokens")


def _read_records(path, thread_id, turn_ids, *, sdk_usage=None):
    before = path.stat()
    totals = {}
    response_ids = set()
    cumulative = 0
    sdk_total = dict.fromkeys(SDK_FIELDS, 0)
    sdk_last = None
    has_meta = False
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            try:
                event = json.loads(line)
            except (ValueError, TypeError) as exc:
                raise ValueError("thread log contains incomplete or invalid JSON") from exc
            payload = event.get("payload")
            if not isinstance(payload, dict):
                continue
            if event.get("type") == "session_meta" and payload.get("id") == thread_id:
                has_meta = True
            if event.get("type") != "token_usage_record" or payload.get("thread_id") != thread_id:
                continue
            turn_id, response_id = payload.get("turn_id"), payload.get("response_id")
            usage = payload.get("usage")
            if (turn_id not in turn_ids or not isinstance(response_id, str) or not response_id
                    or response_id in response_ids or not isinstance(usage, dict)):
                raise ValueError("thread token record has invalid turn or response identity")
            values = [usage.get(name) for name in USAGE_FIELDS]
            if (any(type(value) is not int or value < 0 for value in values)
                    or values[1] > values[0] or values[3] > values[2] or values[4] != values[0] + values[2]):
                raise ValueError("thread token record has invalid values")
            if sdk_usage is not None:
                cache_write = usage.get("cache_write_input_tokens")
                if type(cache_write) is not int or not 0 <= cache_write <= values[0]:
                    raise ValueError("thread token record has invalid cache write usage")
                sdk_last = dict(zip(SDK_FIELDS, (*values, cache_write)))
                for key, count in sdk_last.items():
                    sdk_total[key] += count
            response_ids.add(response_id)
            cumulative += values[4]
            totals[turn_id] = totals.get(turn_id, 0) + values[4]
            thread_total = payload.get("thread_token_usage")
            turn_total = payload.get("turn_token_usage")
            if (not isinstance(thread_total, dict) or thread_total.get("total_tokens") != cumulative
                    or not isinstance(turn_total, dict) or turn_total.get("total_tokens") != totals[turn_id]):
                raise ValueError("thread token cumulative totals are inconsistent")
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError("thread log changed while reading")
    if not has_meta or set(totals) != set(turn_ids) or not response_ids:
        raise ValueError("thread log does not prove usage for all turns")
    if sdk_usage is not None and (sdk_usage.get("last") != sdk_last or sdk_usage.get("total") != sdk_total):
        raise ValueError("SDK token breakdown differs from the saved responses")
    return totals, response_ids


def _snapshot(thread):
    turns = []
    started, completed = [], []
    for turn in thread.turns:
        if turn.status.value != "completed" or turn.items_view is None or turn.items_view.value != "full":
            raise ValueError("thread contains an unfinished or partially loaded turn")
        turns.append(turn.id)
        for item in turn.items:
            value = item.model_dump(mode="json", by_alias=True)
            if value.get("type") == "subAgentActivity" and value.get("kind") in ("started", "completed"):
                child = value.get("agentThreadId")
                if not isinstance(child, str) or not child:
                    raise ValueError("subagent event has no thread ID")
                (started if value["kind"] == "started" else completed).append(child)
    if not turns or len(set(turns)) != len(turns) or len(set(started)) != len(started) or set(started) != set(completed):
        raise ValueError("thread history or subagent completion is incomplete")
    return tuple(turns), tuple(started), tuple(completed)


def collect_tree(codex, roots, session_root, max_threads=32):
    """完全取得したthread群の観測token数を返す。欠落は0にしない。"""
    root = Path(session_root).resolve(strict=True)
    if (not isinstance(roots, list) or not roots or len(set(roots)) != len(roots)
            or any(not isinstance(item, str) or not item for item in roots)):
        raise ValueError("root threads must be unique non-empty IDs")
    if type(max_threads) is not int or max_threads < len(roots):
        raise ValueError("invalid thread limit")
    queue = [(thread_id, None) for thread_id in roots]
    seen, responses, reports = set(), set(), []
    while queue:
        thread_id, parent_id = queue.pop(0)
        if thread_id in seen or len(seen) >= max_threads:
            raise ValueError("thread tree contains duplicate IDs or exceeds the limit")
        seen.add(thread_id)
        thread = codex._client.thread_read(thread_id, include_turns=True).thread
        if thread.id != thread_id or thread.parent_thread_id != parent_id or (parent_id is None and thread.forked_from_id is not None):
            raise ValueError("thread identity or parent does not match")
        snapshot = _snapshot(thread)
        if not thread.path:
            raise ValueError("thread has no local usage log")
        path = Path(thread.path).resolve(strict=True)
        try:
            inside_root = any(os.path.samefile(parent, root) for parent in path.parents)
        except OSError as exc:
            raise ValueError("cannot verify the thread log location") from exc
        if not inside_root:
            raise ValueError("thread log is outside the approved session root")
        if not path.name.endswith("-" + thread_id + ".jsonl"):
            raise ValueError("thread log name does not match its ID")
        turn_totals, response_ids = _read_records(path, thread_id, snapshot[0])
        if responses.intersection(response_ids):
            raise ValueError("response appears in multiple threads")
        responses.update(response_ids)
        again = codex._client.thread_read(thread_id, include_turns=True).thread
        if again.id != thread_id or again.parent_thread_id != parent_id or _snapshot(again) != snapshot:
            raise ValueError("thread changed while collecting usage")
        reports.append({"thread_id": thread_id, "parent_thread_id": parent_id, "turn_tokens": turn_totals,
                        "response_count": len(response_ids), "total_tokens": sum(turn_totals.values())})
        queue.extend((child, thread_id) for child in snapshot[1])
    response_hash = hashlib.sha256(json.dumps(sorted(responses), separators=(",", ":")).encode()).hexdigest()
    return {"version": "codex-0.174.0-rollout-observed-v1", "threads": reports,
            "response_ids_sha256": response_hash, "total_tokens": sum(item["total_tokens"] for item in reports),
            "interpretation": "observed lower bound; not a final bill or a hard limit"}


def observe_stages(registry, stages):
    """完了段階のthread群を検証し、LLM使用量の観測下限を記録する。"""
    roots = list(dict.fromkeys(stage["thread_id"] for stage in stages))
    if not roots:
        raise ValueError("SDK stages are missing")
    session_root = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))) / "sessions"
    with Codex(CodexConfig(cwd=str(Path.cwd()), config_overrides=RESTRICTED_CONFIG)) as codex:
        evidence = collect_tree(codex, roots, session_root)
    reports = {item["thread_id"]: item for item in evidence["threads"]}
    expected = {value["thread_id"] for stage in stages for value in stage["roles"].values()}
    if not expected.issubset(reports):
        raise ValueError("saved role threads are missing from the usage tree")
    latest = {stage["thread_id"]: stage for stage in stages}
    for thread_id, stage in latest.items():
        parent_usage = stage.get("parent_usage")
        if (not isinstance(parent_usage, dict) or not isinstance(parent_usage.get("total"), dict)
                or parent_usage["total"].get("total_tokens") != reports[thread_id]["total_tokens"]):
            raise ValueError("stored SDK cumulative usage does not match the thread log")
    evidence_hash = Budget(registry).observe("builder-budget", {"llm_tokens": evidence["total_tokens"]}, evidence)
    return {"evidence_sha256": evidence_hash, "observed_tokens": evidence["total_tokens"],
            "threads": len(evidence["threads"]), "remaining": Budget(registry).remaining("builder-synthetic-v1"),
            "interpretation": evidence["interpretation"]}


def reconcile_builder(directory):
    """完了した合成Builder試行の観測下限を予算台帳に保存する。"""
    registry = Registry(Path(directory) / "registry.sqlite")
    try:
        if registry.get_trial("builder-synthetic-v1")["state"] != "succeeded":
            raise ValueError("builder trial has not completed")
        attempts = {name: registry.get_attempt(name) for name in ("build", "analysis", "review")}
        if any(item["status"] != "succeeded" or not isinstance(item["result"], dict) for item in attempts.values()):
            raise ValueError("SDK stages are not complete")
        build, analysis, review = (attempts[name]["result"] for name in ("build", "analysis", "review"))
        if build["thread_id"] != analysis["thread_id"] or build["thread_id"] == review["thread_id"]:
            raise ValueError("SDK stage thread identities are inconsistent")
        return observe_stages(registry, [build, analysis, review])
    finally:
        registry.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    args = parser.parse_args()
    print(json.dumps(reconcile_builder(args.directory), indent=2))


if __name__ == "__main__":
    main()
