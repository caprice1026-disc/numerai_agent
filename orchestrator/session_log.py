"""Codex セッションログから応答と使用量の証拠を照合する。"""

import hashlib
import json
import os
from pathlib import Path
import uuid

from orchestrator.thread_usage import _read_records


def _log_path(thread_id, *, session_root=None):
    try:
        if str(uuid.UUID(thread_id)) != thread_id:
            raise ValueError
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError("invalid review thread ID") from exc
    if session_root is None:
        session_root = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))) / "sessions"
    root = Path(session_root).resolve(strict=True)
    matches = list(root.rglob("*-" + thread_id + ".jsonl"))
    if len(matches) != 1:
        raise ValueError("review session log is missing or ambiguous")
    path = matches[0].resolve(strict=True)
    if not any(os.path.samefile(parent, root) for parent in path.parents):
        raise ValueError("review session log is outside the session root")
    return path


def _verify_log(path, thread_id, prompt, response, usage, *, sdk_usage=None, turn_id=None):
    before = path.stat()
    raw = path.read_bytes()
    events = [json.loads(line) for line in raw.splitlines()]
    if (before.st_size, before.st_mtime_ns) != (path.stat().st_size, path.stat().st_mtime_ns):
        raise ValueError("review session log changed while reading")
    prompts = [part.get("text") for event in events if event.get("type") == "response_item"
               and event.get("payload", {}).get("role") == "user"
               for part in event["payload"].get("content", []) if part.get("type") == "input_text"]
    completed = [event["payload"] for event in events if event.get("type") == "event_msg"
                 and event.get("payload", {}).get("type") == "task_complete"]
    if prompts.count(prompt) != 1 or len(completed) != 1 or json.loads(completed[0]["last_agent_message"]) != response:
        raise ValueError("review request or response does not match the session log")
    if turn_id is not None and completed[0].get("turn_id") != turn_id:
        raise ValueError("SDK turn ID differs from the session log")
    threads = usage.get("threads")
    if (usage.get("version") != "codex-0.174.0-rollout-observed-v1"
            or usage.get("interpretation") != "observed lower bound; not a final bill or a hard limit"
            or not isinstance(threads, list) or len(threads) != 1 or threads[0].get("thread_id") != thread_id
            or threads[0].get("parent_thread_id") is not None):
        raise ValueError("review usage tree is incomplete")
    turns = threads[0].get("turn_tokens")
    if not isinstance(turns, dict) or len(turns) != 1 or completed[0].get("turn_id") not in turns:
        raise ValueError("review usage does not match completed turn")
    observed, response_ids = _read_records(path, thread_id, set(turns), sdk_usage=sdk_usage)
    response_json = json.dumps(sorted(response_ids), separators=(",", ":")).encode()
    response_hash = hashlib.sha256(response_json).hexdigest()
    if (observed != turns or usage.get("total_tokens") != sum(turns.values())
            or threads[0].get("total_tokens") != sum(turns.values())
            or threads[0].get("response_count") != len(response_ids) or usage.get("response_ids_sha256") != response_hash):
        raise ValueError("review token evidence is inconsistent")
    return hashlib.sha256(raw).hexdigest()
