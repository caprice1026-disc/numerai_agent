"""SDK 0.174.0 が記録した、課題に共通する開始入力を照合する。"""

import hashlib
import json
from pathlib import Path, PurePosixPath

from registry.store import _json


def _digest(value):
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def verify_preflight(codex, started, context):
    observed = {"model": started.model, "provider": started.model_provider, "cli_version": started.thread.cli_version,
                "effort": started.reasoning_effort.value if started.reasoning_effort is not None else None}
    server = codex.metadata.serverInfo
    reported_version = (server.version or "").split(maxsplit=1) if server is not None else []
    if started.thread.turns or observed != context or reported_version[:1] != [context["cli_version"]]:
        raise ValueError("preflight model context differs from registration")
    return observed


def read_context(path, thread_id):
    """記録からモデルと推論設定だけを抜き出す。"""
    path = Path(path)
    before = path.stat()
    data = path.read_bytes()
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError("thread log changed while reading")
    events = [json.loads(line) for line in data.splitlines()]
    metadata = [event["payload"] for event in events if event.get("type") == "session_meta"
                and event.get("payload", {}).get("id") == thread_id]
    contexts = [event["payload"] for event in events if event.get("type") == "turn_context"]
    if len(metadata) != 1 or len(contexts) != 1 or not isinstance(contexts[0].get("model"), str):
        raise ValueError("thread model context is incomplete")
    return {"model": contexts[0]["model"], "effort": contexts[0].get("effort"),
            "provider": metadata[0].get("model_provider"), "cli_version": metadata[0].get("cli_version"),
            "log_sha256": hashlib.sha256(data).hexdigest()}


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


def initial_input_sha256(path, request, workspace, log_sha256, *, recorded_posix=False):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != log_sha256:
        raise ValueError("session log changed while verifying the initial input")
    events = [json.loads(line) for line in raw.splitlines()]
    metadata = [event["payload"] for event in events if event.get("type") == "session_meta"]
    if len(metadata) != 1 or not isinstance(metadata[0].get("base_instructions"), dict):
        raise ValueError("session log has no unique base instructions")
    cwd = metadata[0]["cwd"]
    if recorded_posix:
        workspace = PurePosixPath(workspace)
        same_workspace = workspace.is_absolute() and cwd == workspace.as_posix()
    else:
        workspace = workspace.resolve(strict=True)
        same_workspace = Path(cwd).resolve(strict=True) == workspace
    if not same_workspace:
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
