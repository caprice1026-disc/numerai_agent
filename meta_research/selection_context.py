"""SDK 0.174.0 が記録した、課題に共通する開始入力を照合する。"""

import hashlib
import json
from pathlib import Path

from meta_research.suite_ledger import _digest


def instruction_sources_sha256(started):
    if "instruction_sources" not in started.model_fields_set or started.instruction_sources is None:
        raise ValueError("Codex did not attest its instruction sources")
    sources = []
    for source in started.instruction_sources:
        path = Path(source.root)
        if not path.is_absolute() or not path.is_file():
            raise ValueError("Codex instruction source is not a local file")
        sources.append(hashlib.sha256(path.read_bytes()).hexdigest())
    return _digest(sources)


def initial_input_sha256(path, request, workspace, log_sha256):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != log_sha256:
        raise ValueError("session log changed while verifying the initial input")
    events = [json.loads(line) for line in raw.splitlines()]
    metadata = [event["payload"] for event in events if event.get("type") == "session_meta"]
    if len(metadata) != 1 or not isinstance(metadata[0].get("base_instructions"), dict):
        raise ValueError("session log has no unique base instructions")
    cwd = metadata[0]["cwd"]
    workspace = workspace.resolve(strict=True)
    if Path(cwd).resolve(strict=True) != workspace:
        raise ValueError("session log is for a different workspace")
    messages = []
    requests = 0
    for event in events:
        if event.get("type") != "response_item":
            continue
        item = event["payload"].copy()
        kind, role = item["type"], item.get("role")
        if kind == "reasoning" or (kind == "message" and role == "assistant"):
            continue
        item.pop("id", None)
        metadata_key = "internal_chat_message_metadata_passthrough"
        if isinstance(item.get(metadata_key), dict):
            item[metadata_key] = {key: value for key, value in item[metadata_key].items()
                                  if key not in {"create_time", "turn_id"}}
        if kind == "additional_tools" and role == "developer" and isinstance(item.get("tools"), list):
            messages.append(item)
            continue
        if kind != "message" or role not in {"user", "developer", "system"} or not isinstance(item.get("content"), list):
            raise ValueError("unexpected session input item")
        for part in item["content"]:
            text = part.get("text")
            if part.get("type") != "input_text" or not isinstance(text, str):
                raise ValueError("unexpected session input content")
            if role == "user" and text == request:
                requests += 1
                part["text"] = None
            elif role == "user" and text.startswith("<environment_context>"):
                if f"<cwd>{cwd}</cwd>" not in text:
                    raise ValueError("environment input is for a different workspace")
                part["text"] = text.replace(cwd, "[trial-workspace]")
            elif role == "developer":
                part["text"] = text.replace(workspace.as_posix(), "[trial-workspace]")
        messages.append(item)
    if requests != 1:
        raise ValueError("session input does not contain exactly one copy of the request")
    return _digest({"base_instructions": metadata[0]["base_instructions"], "messages": messages})
