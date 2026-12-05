"""単一ターンのResponses要求を送信前に予約する。"""

from contextlib import closing, contextmanager
from dataclasses import dataclass, field
import hashlib
from http.client import HTTPSConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import secrets
from threading import Thread
import time
import uuid

from meta_research.provider_transport import ProviderHttpLedger, TransportRefused, valid_provider_request_id
from orchestrator.budget import Budget
from registry.store import Registry, _json


INPUT_KEYS = {"model", "input", "instructions", "reasoning", "text"}
SDK_KEYS = INPUT_KEYS | {"client_metadata", "include", "parallel_tool_calls", "prompt_cache_key",
                         "store", "stream", "tool_choice", "tools", "max_output_tokens"}
MAX_REQUEST_BYTES = 1024 * 1024
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
LOCAL_PROVIDER = "local_meter"


def provider_overrides(overrides, model, url):
    prefix = f"model_providers.{LOCAL_PROVIDER}"
    return tuple(option for option in overrides if not option.startswith("mcp_servers.")) + (
        f'{prefix}.name="Controlled Responses"', f"{prefix}.base_url={_json(url)}",
        f'{prefix}.wire_api="responses"', f"{prefix}.requires_openai_auth=false",
        f"{prefix}.supports_websockets=false", f"{prefix}.request_max_retries=0", f"{prefix}.stream_max_retries=0",
        f"model_provider={_json(LOCAL_PROVIDER)}", f"model={_json(model)}", "mcp_servers={}",
    )


def provider_environment(home):
    return {"CODEX_HOME": str(home), "OPENAI_API_KEY": "", "NUMERAI_META_OPENAI_API_KEY": ""}


class BudgetRefused(ValueError):
    """送信を拒否した。"""


def wire_template_sha256(payload, prompt):
    """計数用の入力から、指定されたユーザー課題だけを除いた構造を固定する。"""
    matches = [(message_index, part_index)
               for message_index, message in enumerate(payload["input"]) if message["role"] == "user"
               for part_index, part in enumerate(message["content"]) if part["text"] == prompt]
    if len(matches) != 1:
        raise BudgetRefused("provider input template requires exactly one matching user prompt")
    message_index, part_index = matches[0]
    messages = list(payload["input"])
    message = messages[message_index]
    parts = list(message["content"])
    parts[part_index] = {**parts[part_index], "text": None}
    messages[message_index] = {**message, "content": parts}
    return hashlib.sha256(_json({**payload, "input": messages}).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class GenerationSlot:
    id: str
    prompt: str
    schema: dict
    deadline: float
    wire_sha256: str | None = None
    template_sha256: str | None = field(default=None, kw_only=True)

    def require_time(self):
        if time.monotonic() >= self.deadline:
            raise BudgetRefused("trial deadline elapsed")

    def verify(self, payload):
        self.require_time()
        prompts = [part["text"] for item in payload["input"] if item["role"] == "user" for part in item["content"]]
        text = payload.get("text")
        output_format = text.get("format") if isinstance(text, dict) else None
        if (prompts.count(self.prompt) != 1 or not isinstance(output_format, dict) or output_format.get("type") != "json_schema"
                or output_format.get("strict") is not True or output_format.get("schema") != self.schema):
            raise BudgetRefused("generation differs from the registered prompt or schema")
        if self.wire_sha256 is not None and hashlib.sha256(_json(payload).encode()).hexdigest() != self.wire_sha256:
            raise BudgetRefused("generation differs from the frozen provider input")
        if self.template_sha256 is not None and wire_template_sha256(payload, self.prompt) != self.template_sha256:
            raise BudgetRefused("generation differs from the frozen provider input template")


def _payload(body, model, cap):
    if not isinstance(body, dict) or set(body) - SDK_KEYS or body.get("model") != model or body.get("stream") is not True:
        raise BudgetRefused("unsupported generation request")
    if body.get("store") not in (None, False) or body.get("tools") not in (None, []):
        raise BudgetRefused("only prompt-only generation is supported")
    if not isinstance(body.get("input"), list):
        raise BudgetRefused("single-turn text messages are required")
    messages = []
    for item in body["input"]:
        if isinstance(item, dict) and item.get("type") == "additional_tools":
            continue  # Provider-side tool access is intentionally excluded from this contract.
        if (not isinstance(item, dict) or item.get("type") != "message"
                or item.get("role") not in ("system", "developer", "user") or not isinstance(item.get("content"), list)
                or not item["content"]):
            raise BudgetRefused("unsupported input item")
        parts = item["content"]
        if any(not isinstance(part, dict) or set(part) != {"type", "text"} or part["type"] != "input_text"
               or not isinstance(part["text"], str) for part in parts):
            raise BudgetRefused("only inline text input is supported")
        messages.append({"type": "message", "role": item["role"], "content": parts})
    if not messages or not any(item["role"] == "user" for item in messages):
        raise BudgetRefused("a user message is required")
    count_fields = {**{key: body[key] for key in INPUT_KEYS - {"input"} if key in body},
                    "input": messages, "truncation": "disabled"}
    requested_cap = body.get("max_output_tokens", cap)
    if type(requested_cap) is not int or requested_cap < 16:
        raise BudgetRefused("output limit is invalid")
    return count_fields, min(requested_cap, cap)


def _answer_sha256(messages):
    if len(messages) != 1 or messages[0].get("role") != "assistant" or messages[0].get("status") != "completed":
        return None
    content = messages[0].get("content")
    if (not isinstance(content, list) or len(content) != 1 or not isinstance(content[0], dict)
            or content[0].get("type") != "output_text" or not isinstance(content[0].get("text"), str)):
        return None
    try:
        answer = json.loads(content[0]["text"])
    except ValueError:
        return None
    return hashlib.sha256(_json(answer).encode("utf-8")).hexdigest() if isinstance(answer, dict) else None


def _terminal_usage(data, model, *, bind_answer=False):
    terminal = []
    messages = []
    decoded = None
    for event in data.replace(b"\r\n", b"\n").split(b"\n\n"):
        payload = b"\n".join(line[5:].lstrip(b" ") for line in event.split(b"\n") if line.startswith(b"data:"))
        if not payload or payload == b"[DONE]":
            continue
        decoded = json.loads(payload)
        if decoded.get("type") in ("response.completed", "response.incomplete", "response.failed", "error"):
            terminal.append(decoded)
        if bind_answer and decoded.get("type") == "response.output_item.done":
            item = decoded.get("item")
            if isinstance(item, dict) and item.get("type") == "message":
                messages.append(item)
    if (len(terminal) != 1 or terminal[0] is not decoded
            or decoded["type"] not in ("response.completed", "response.incomplete")):
        raise ValueError("generation lacks one terminal usage response")
    response = terminal[0]["response"]
    response_id, usage = response["id"], response["usage"]
    if (not isinstance(response_id, str) or not response_id or response.get("model") != model
            or response.get("status") != terminal[0]["type"].removeprefix("response.")):
        raise ValueError("terminal response identity or status differs")
    counts = {key: usage[key] for key in ("input_tokens", "output_tokens", "total_tokens")}
    if (any(type(value) is not int or value < 0 for value in counts.values())
            or counts["total_tokens"] != counts["input_tokens"] + counts["output_tokens"]):
        raise ValueError("provider usage is inconsistent")
    evidence = {"response_id": response_id, "status": response["status"], **counts}
    if bind_answer:
        evidence["answer_sha256"] = _answer_sha256(messages)
    return evidence


class OpenAIResponses:
    """固定した公式HTTPSエンドポイントへ1回ずつ送信する。"""

    def __init__(self, api_key, *, path, study_arm, request_budget):
        if not api_key:
            raise ValueError("a dedicated OpenAI API key is required")
        self.api_key = api_key
        self.transport = ProviderHttpLedger(path, study_arm, request_budget)

    def _post(self, path, body, *, operation, accepts, limit, slot_id):
        payload = _json(body).encode("utf-8")
        input_payload = _json({key: value for key, value in body.items() if key in INPUT_KEYS | {"truncation"}}).encode("utf-8")
        try:
            request_id = self.transport.start(slot_id, operation, hashlib.sha256(payload).hexdigest(),
                                              hashlib.sha256(input_payload).hexdigest())
        except TransportRefused as exc:
            raise BudgetRefused(str(exc)) from exc
        headers = {"Authorization": "Bearer " + self.api_key, "Content-Type": "application/json",
                   "Accept": accepts, "X-Client-Request-Id": request_id}
        state, status, provider_id, response_sha256 = "unknown", None, None, None
        try:
            with closing(HTTPSConnection("api.openai.com", timeout=30)) as connection:
                connection.request("POST", path, body=payload, headers=headers)
                with connection.getresponse() as response:
                    status = response.status
                    supplied_id = response.getheader("x-request-id")
                    if valid_provider_request_id(supplied_id):
                        provider_id = supplied_id
                    content_type = response.getheader("Content-Type", "").split(";")[0]
                    if status != 200 or content_type != accepts or provider_id is None:
                        state = "rejected"
                        raise OSError("provider did not return an accepted response")
                    data = response.read(limit + 1)
                    if len(data) > limit:
                        raise OSError("provider response exceeds its transport limit")
                    length = response.getheader("Content-Length")
                    if length is not None and (not length.isascii() or not length.isdecimal() or int(length) != len(data)):
                        raise OSError("provider response length does not match its header")
            response_sha256 = hashlib.sha256(data).hexdigest()
            state = "received"
            return data
        finally:
            self.transport.finish(slot_id, operation, state=state, http_status=status,
                                  provider_request_id=provider_id, response_sha256=response_sha256)

    def count(self, body, request_id):
        data = self._post("/v1/responses/input_tokens", body, operation="count", accepts="application/json", limit=8192,
                          slot_id=request_id)
        result = json.loads(data)
        if result.get("object") != "response.input_tokens":
            raise ValueError("provider response is not an input token count")
        return result["input_tokens"]

    def generate(self, body, request_id):
        return self._post("/v1/responses", body, operation="generate", accepts="text/event-stream",
                          limit=MAX_RESPONSE_BYTES, slot_id=request_id)


class ResponseMeter:
    def __init__(self, path, study_arm, *, model, token_budget, request_budget, output_limit, upstream):
        if not isinstance(model, str) or not model or type(output_limit) is not int or output_limit < 16:
            raise ValueError("model and output limit must be fixed")
        self.path, self.study_arm, self.model = path, study_arm, model
        self.output_limit, self.upstream = output_limit, upstream
        with closing(Registry(path)) as registry:
            registry.register_trial(study_arm, {"kind": "prompt-only response meter", "model": model, "output_limit": output_limit})
            Budget(registry).configure(study_arm, {"llm_tokens": token_budget, "requests": request_budget})

    def send(self, request, *, slot=None):
        counted, limit = _payload(request, self.model, self.output_limit)
        if slot is not None:
            slot.verify(counted)
        request_id = uuid.uuid4().hex if slot is None else slot.id
        outbound = {**counted, "stream": True, "store": False, "max_output_tokens": limit}
        fingerprint = hashlib.sha256(_json(outbound).encode("utf-8")).hexdigest()
        dispatch_key = f"{request_id}:{fingerprint}"
        with closing(Registry(self.path)) as registry:
            ledger = Budget(registry)
            if slot is not None and registry.connection.execute("SELECT 1 FROM attempts WHERE attempt_id=?", (request_id,)).fetchone():
                raise BudgetRefused("generation slot already consumed")
            registry.reserve_attempt(request_id, request_id, self.study_arm, "provider-request", dispatch_key)
            prior_failure = registry.connection.execute(
                "SELECT 1 FROM attempts WHERE trial_id=? AND stage='provider-request' AND status IN ('failed', 'interrupted') LIMIT 1",
                (self.study_arm,)).fetchone()
            remaining = ledger.remaining(self.study_arm)
            if prior_failure or remaining["requests"] < 1 or remaining["llm_tokens"] <= limit:
                reason = "earlier generation has unresolved usage or violated a bound" if prior_failure else "budget exceeded"
                registry.finish_attempt(request_id, "cancelled", {"reason": reason})
                raise BudgetRefused(reason)
            try:
                tokens = self.upstream.count(counted, request_id)
                if type(tokens) is not int or tokens <= 0:
                    raise ValueError("provider input token count is missing")
                if slot is not None:
                    slot.require_time()
            except Exception:
                registry.finish_attempt(request_id, "cancelled", {"reason": "input count could not be verified"})
                raise
            try:
                ledger.reserve(self.study_arm, request_id, {"llm_tokens": tokens + limit, "requests": 1})
            except ValueError as exc:
                registry.finish_attempt(request_id, "cancelled", {"reason": str(exc)})
                raise BudgetRefused(str(exc)) from exc
            if not registry.start_attempt(request_id, dispatch_key):
                raise RuntimeError("generation already started")
            commitment = {"input_count": tokens, "output_limit": limit, "request_sha256": fingerprint}
            bind_answer = slot is not None and slot.template_sha256 is not None
            try:
                if slot is not None:
                    slot.require_time()
                data = self.upstream.generate(outbound, request_id)
                evidence = _terminal_usage(data, self.model, bind_answer=bind_answer)
            except Exception:
                registry.finish_attempt(request_id, "interrupted", {**commitment, "usage_complete": False})
                raise
            evidence.update(commitment)
            previous = registry.connection.execute(
                "SELECT result FROM attempts WHERE trial_id=? AND stage='provider-request' AND status='succeeded'",
                (self.study_arm,))
            if any(json.loads(result).get("response_id") == evidence["response_id"] for (result,) in previous):
                registry.finish_attempt(request_id, "failed", {**evidence, "reason": "duplicate provider response ID"})
                raise ValueError("provider repeated a response identity")
            ledger.observe(request_id, {"llm_tokens": evidence["total_tokens"], "requests": 1}, evidence)
            if evidence["input_tokens"] != tokens or evidence["output_tokens"] > limit:
                registry.finish_attempt(request_id, "failed", evidence)
                raise ValueError("provider usage differs from its admitted bound")
            if bind_answer and evidence["status"] == "completed" and evidence["answer_sha256"] is None:
                registry.finish_attempt(request_id, "failed", evidence)
                raise ValueError("provider completion lacks a unique structured answer")
            if slot is not None and time.monotonic() >= slot.deadline:
                registry.finish_attempt(request_id, "interrupted", evidence)
                raise BudgetRefused("terminal response arrived after the trial deadline")
            registry.finish_attempt(request_id, "succeeded", evidence)
            return data


@contextmanager
def metered_endpoint(meter, *, slot=None):
    path = "/" + secrets.token_urlsafe(24) + "/v1"

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def setup(self):
            self.request.settimeout(10)
            super().setup()

        def do_POST(self):
            if self.path != path + "/responses" or self.headers.get("Upgrade") or self.headers.get("Transfer-Encoding"):
                self.send_error(404)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= MAX_REQUEST_BYTES:
                    self.send_error(413)
                    return
                request = json.loads(self.rfile.read(size))
            except (ValueError, OSError):
                self.send_error(400)
                return
            try:
                data = meter.send(request, slot=slot)
            except BudgetRefused:
                self.send_error(429, "generation was not admitted")
                return
            except Exception:
                self.send_error(502, "generation could not be verified")
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}{path}"
        finally:
            server.shutdown()
            thread.join()
