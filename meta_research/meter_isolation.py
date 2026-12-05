"""通信隔離された SDK の生成要求をホストで検証し、計測する。"""

from contextlib import closing, contextmanager
import base64
import hashlib
import json
import math
import os
from pathlib import Path
from queue import Empty, Queue
import re
import socket
import subprocess
import sys
from threading import Thread, Timer
import time
import uuid

from openai_codex import Codex, CodexConfig, Thread as CodexThread
from openai_codex.generated.v2_all import ThreadStartParams

from meta_research.response_meter import (BudgetRefused, GenerationSlot, LOCAL_PROVIDER, _payload,
                                         metered_endpoint, provider_environment, provider_overrides, wire_template_sha256)
from meta_research.selection_context import initial_input_sha256, instruction_sources_sha256, read_context, verify_preflight
from orchestrator.container_runner import _docker, _inspect as _listed_container
from orchestrator.sdk_probe import RESTRICTED_CONFIG, SCHEMA, run_turn, verify_mcp_scope, verify_thread_identity
from orchestrator.session_log import _log_path, _verify_log
from orchestrator.thread_usage import collect_tree
from registry.store import Registry, _json


PROMPT = 'Return {"result":0} for this isolated synthetic transport check.'
SDK_VERSION = "0.174.0"
FRAME_LIMIT = 6 * 1024 * 1024
TRANSCRIPT_LIMIT = 4 * 1024 * 1024
ISOLATED_WORKSPACE = "/tmp/numerai-sdk-proof"
ISOLATED_CONFIG = RESTRICTED_CONFIG + ("features.shell_tool=false", "features.skill_search=false",
                                      "features.memories=false", "features.hooks=false", "project_doc_max_bytes=0")
SOURCES = ("meta_research/meter_isolation.py", "meta_research/response_meter.py", "orchestrator/container_runner.py",
           "meta_research/provider_transport.py", "meta_research/selection_context.py", "orchestrator/budget.py", "orchestrator/sdk_probe.py",
           "orchestrator/session_log.py", "orchestrator/thread_usage.py", "registry/store.py")


def _send(stream, value):
    data = (_json(value) + "\n").encode("utf-8")
    if len(data) > FRAME_LIMIT:
        raise ValueError("isolated exchange frame is too large")
    stream.write(data)
    stream.flush()


def _decode(data):
    if not isinstance(data, bytes) or len(data) > FRAME_LIMIT or not data.endswith(b"\n"):
        raise ValueError("isolated exchange frame is missing or too large")
    value = json.loads(data)
    if not isinstance(value, dict):
        raise ValueError("isolated exchange requires a JSON object")
    return value


class _Relay:
    refused = False

    def send(self, request, *, slot=None):
        _send(sys.stdout.buffer, {"kind": "request", "body": request})
        reply = _decode(sys.stdin.buffer.readline(FRAME_LIMIT + 1))
        if reply == {"kind": "refused"}:
            self.refused = True
            raise BudgetRefused("host did not admit generation")
        if set(reply) != {"kind", "data"} or reply["kind"] != "response":
            raise ValueError("unexpected host response")
        return base64.b64decode(reply["data"], validate=True)


def container_main(model):
    names = sorted(name for _, name in socket.if_nameindex())
    if names != ["lo"] or os.geteuid() != 65534 or any(os.getenv(name) for name in (
            "OPENAI_API_KEY", "NUMERAI_META_OPENAI_API_KEY")):
        raise ValueError("unexpected network, user or credentials inside SDK container")
    setup = _decode(sys.stdin.buffer.readline(FRAME_LIMIT + 1))
    if (set(setup) != {"prompt", "schema", "effort", "instruction_sources_sha256", "retain_transcript"}
            or type(setup["retain_transcript"]) is not bool):
        raise ValueError("invalid isolated SDK setup")
    prompt, schema, effort = setup["prompt"], setup["schema"], setup["effort"]
    context = {"model": model, "provider": LOCAL_PROVIDER, "cli_version": SDK_VERSION, "effort": effort}
    workspace = Path(ISOLATED_WORKSPACE)
    workspace.mkdir()
    home = workspace / "home"
    home.mkdir()
    relay = _Relay()
    transcript = None
    with metered_endpoint(relay) as url:
        options = provider_overrides(ISOLATED_CONFIG, model, url)
        with Codex(CodexConfig(cwd=str(workspace), config_overrides=options, env=provider_environment(home))) as codex:
            started = codex._client.thread_start(ThreadStartParams(
                model=model, model_provider=LOCAL_PROVIDER, cwd=str(workspace), sandbox="read-only",
                approval_policy="never", config={"model_reasoning_effort": effort}))
            verify_preflight(codex, started, context)
            sources_hash = instruction_sources_sha256(started)
            if setup["instruction_sources_sha256"] not in (None, sources_hash):
                raise ValueError("isolated instruction sources differ from registration")
            thread = CodexThread(codex._client, started.thread.id)
            verify_mcp_scope(codex, thread)
            proof = {"status": "refused", "interfaces": names, "sdk_version": SDK_VERSION,
                     "configured_context": context, "instruction_sources_sha256": sources_hash}
            try:
                result = run_turn(thread, prompt, timeout_seconds=45, output_schema=schema)
            except RuntimeError:
                if not relay.refused:
                    raise
            else:
                if result.status.value != "completed" or result.final_response is None or result.usage is None:
                    raise ValueError("isolated SDK did not complete the task")
                answer = json.loads(result.final_response)
                sessions = home / "sessions"
                sdk_usage = result.usage.model_dump(mode="json")
                usage = collect_tree(codex, [thread.id], sessions, max_threads=1)
                log = _log_path(thread.id, session_root=sessions)
                log_hash = _verify_log(log, thread.id, prompt, answer, usage, sdk_usage=sdk_usage, turn_id=result.id)
                observed = read_context(log, thread.id)
                if observed != {**context, "log_sha256": log_hash}:
                    raise ValueError("isolated session log model context differs from configuration")
                types = sorted({getattr(item.root if hasattr(item, "root") else item, "type", "unknown")
                                for item in result.items})
                if set(types) - {"userMessage", "agentMessage", "reasoning"}:
                    raise ValueError("unexpected item in an isolated prompt-only turn")
                proof.update(status="observed", thread_id=thread.id, turn_id=result.id, answer=answer,
                             sdk_usage=sdk_usage, usage=usage, context=observed, item_types=types,
                             identity=verify_thread_identity(codex, thread.id, None, None),
                             initial_input_sha256=initial_input_sha256(log, prompt, workspace, log_hash))
                if setup["retain_transcript"]:
                    with log.open("rb") as stream:
                        raw = stream.read(TRANSCRIPT_LIMIT + 1)
                    if not 0 < len(raw) <= TRANSCRIPT_LIMIT or hashlib.sha256(raw).hexdigest() != log_hash:
                        raise ValueError("isolated transcript is oversized or differs from the verified log")
                    transcript = base64.b64encode(raw).decode("ascii")
    response = {"kind": "result", "proof": proof}
    if transcript is not None:
        response["transcript"] = transcript
    _send(sys.stdout.buffer, response)


def _read_output(stream, queue):
    for _ in range(3):  # request, result, EOF
        data = stream.readline(FRAME_LIMIT + 1)
        queue.put(data)
        if not data or len(data) > FRAME_LIMIT:
            return


def _inspect(job):
    return json.loads(_docker("inspect", job, timeout=10).stdout)[0]


def _verify_container(info, image, source_sha256):
    host, config = info["HostConfig"], info["Config"]
    mounts = info["Mounts"]
    if (info["Image"] != image or config["Labels"].get("numerai.isolated_sources") != source_sha256
            or host["NetworkMode"] != "none" or host["PortBindings"] or host["PublishAllPorts"] or host["Privileged"]
            or host["LogConfig"]["Type"] != "none" or not host["ReadonlyRootfs"]
            or host["CapAdd"] or host["CapDrop"] != ["ALL"] or set(host["Tmpfs"]) != {"/tmp"}
            or "no-new-privileges" not in host["SecurityOpt"] or host["PidsLimit"] != 64
            or host["Memory"] != 512 * 1024 * 1024 or host["NanoCpus"] != 10**9
            or config["User"] != "65534:65534" or config["Tty"] or not config["OpenStdin"]
            or len(mounts) != 1 or mounts[0]["Type"] != "bind" or mounts[0]["Destination"] != "/input" or mounts[0]["RW"]):
        raise ValueError("effective Docker configuration differs from the approved boundary")


def _boundary_config(info):
    """Keep only the inspected fields needed to replay the boundary checks."""
    host, config = info["HostConfig"], info["Config"]
    host_fields = ("NetworkMode", "PortBindings", "PublishAllPorts", "Privileged", "ReadonlyRootfs",
                   "CapAdd", "CapDrop", "PidsLimit", "Memory", "NanoCpus")
    return {
        "Image": info["Image"],
        "HostConfig": {**{name: host[name] for name in host_fields},
                       "LogConfig": {"Type": host["LogConfig"]["Type"]},
                       "Tmpfs": dict.fromkeys(host["Tmpfs"]),
                       "SecurityOpt": [flag for flag in host["SecurityOpt"] if flag == "no-new-privileges"]},
        "Config": {**{name: config[name] for name in ("User", "Tty", "OpenStdin")},
                   "Labels": {"numerai.isolated_sources": config["Labels"]["numerai.isolated_sources"]}},
        "Mounts": [{name: mount[name] for name in ("Type", "Destination", "RW")} for mount in info["Mounts"]],
    }


def verify_boundary_record(record, image, source_sha256):
    """Verify the archived Docker configuration and observed clean exit."""
    if not isinstance(record, dict) or set(record) != {"config", "state"}:
        raise ValueError("invalid Docker boundary record")
    config, state = record["config"], record["state"]
    if (not isinstance(state, dict) or set(state) != {"Status", "ExitCode"}
            or state["Status"] != "exited" or type(state["ExitCode"]) is not int or state["ExitCode"] != 0):
        raise ValueError("Docker boundary record lacks a clean exit")
    try:
        if _json(config) != _json(_boundary_config(config)):
            raise ValueError("Docker boundary record contains unrecognized configuration fields")
        host, settings = config["HostConfig"], config["Config"]
        if (any(type(host[name]) is not bool for name in ("PublishAllPorts", "Privileged", "ReadonlyRootfs"))
                or any(type(settings[name]) is not bool for name in ("Tty", "OpenStdin"))
                or any(type(mount["RW"]) is not bool for mount in config["Mounts"])
                or host["PortBindings"] not in (None, {}) or host["CapAdd"] not in (None, [])):
            raise ValueError("Docker boundary record has invalid configuration values")
        _verify_container(config, image, source_sha256)
    except (AttributeError, KeyError, TypeError) as exc:
        raise ValueError("Docker boundary record has invalid configuration shape") from exc


def _stop(job):
    _docker("stop", "--time", "0", job, timeout=15, check=False)


def _remove(job):
    state = _inspect(job)["State"]
    if state["Status"] == "running":
        _stop(job)
        state = _inspect(job)["State"]
    if state["Status"] not in {"created", "exited"}:
        raise RuntimeError("isolated container termination was not established")
    _docker("rm", job, timeout=10)
    return state


def _save_transcript(path, encoded, expected_sha256):
    if not isinstance(encoded, str) or len(encoded) > 4 * ((TRANSCRIPT_LIMIT + 2) // 3):
        raise ValueError("isolated transcript exceeds the transport limit")
    raw = base64.b64decode(encoded, validate=True)
    if not 0 < len(raw) <= TRANSCRIPT_LIMIT or hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("isolated transcript does not match the observed log")
    with Path(path).open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def isolated_observe(job, slot, model, *, meter=None, output_limit=16, effort="low", instruction_sources=None,
                     transcript_path=None):
    deadline = slot.deadline
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("isolated SDK deadline elapsed before launch")
    timer = Timer(remaining, _stop, [job])
    timer.daemon = True
    timer.start()
    attached = None
    try:
        attached = subprocess.Popen(["docker", "start", "-ai", job], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL)
        frames = Queue(maxsize=3)
        reader = Thread(target=_read_output, args=(attached.stdout, frames), daemon=True)
        reader.start()
        _send(attached.stdin, {"prompt": slot.prompt, "schema": slot.schema, "effort": effort,
                              "instruction_sources_sha256": instruction_sources,
                              "retain_transcript": transcript_path is not None})
        request = _decode(frames.get(timeout=max(0, deadline - time.monotonic())))
        if set(request) != {"kind", "body"} or request["kind"] != "request":
            raise ValueError("the container did not send the fixed generation request")
        cap = meter.output_limit if meter is not None else output_limit
        counted, effective_cap = _payload(request["body"], model, cap)
        if effective_cap != cap:
            raise BudgetRefused("isolated generation attempted a different output limit")
        wire_sha256 = hashlib.sha256(_json(counted).encode()).hexdigest()
        template_sha256 = wire_template_sha256(counted, slot.prompt)
        reply = {"kind": "refused"}
        if meter is None:
            slot.verify(counted)
        else:
            try:
                data = meter.send(request["body"], slot=slot)
                reply = {"kind": "response", "data": base64.b64encode(data).decode("ascii")}
            except BudgetRefused:
                pass
        if time.monotonic() >= deadline:
            raise TimeoutError("isolated SDK deadline elapsed")
        _send(attached.stdin, reply)
        result = _decode(frames.get(timeout=max(0, deadline - time.monotonic())))
        admitted = reply["kind"] == "response"
        fields = {"kind", "proof"}
        if admitted and transcript_path is not None:
            fields.add("transcript")
        if set(result) != fields or result["kind"] != "result":
            raise ValueError("the container did not return the isolated proof")
        if frames.get(timeout=max(0, deadline - time.monotonic())) != b"":
            raise ValueError("the container emitted an unexpected extra frame")
        if attached.wait(timeout=max(0, deadline - time.monotonic())) != 0 or time.monotonic() >= deadline:
            raise RuntimeError("isolated SDK did not exit within its deadline")
        proof = result["proof"]
        expected = "observed" if admitted else "refused"
        if (proof["status"] != expected or proof["interfaces"] != ["lo"] or proof["sdk_version"] != SDK_VERSION
                or proof["configured_context"] != {"model": model, "provider": LOCAL_PROVIDER,
                                                    "cli_version": SDK_VERSION, "effort": effort}):
            raise ValueError("container proof differs from the authorized trial")
        if "transcript" in result:
            _save_transcript(transcript_path, result["transcript"], proof["context"]["log_sha256"])
        return wire_sha256, template_sha256, proof, admitted
    except (Empty, subprocess.TimeoutExpired) as exc:
        raise TimeoutError("isolated SDK did not finish in time") from exc
    finally:
        timer.cancel()
        timer.join(timeout=16)
        if attached is not None:
            try:
                if attached.poll() is None:
                    _stop(job)
            finally:
                if attached.poll() is None:
                    attached.kill()
                attached.wait(timeout=5)
                attached.stdin.close()
                attached.stdout.close()


@contextmanager
def isolated_container(directory, image, model, deadline):
    if (not isinstance(image, str) or not re.fullmatch(r"sha256:[a-f0-9]{64}", image)
            or not isinstance(model, str) or not model):
        raise ValueError("isolation requires a fixed local image ID and model")
    root = Path(directory).resolve()
    root.mkdir(exist_ok=False)
    sources = root / "sources"
    repository = Path(__file__).resolve().parents[1]
    manifest = {}
    for name in SOURCES:
        data = (repository / name).read_bytes()
        target = sources / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        manifest[name] = hashlib.sha256(data).hexdigest()
    source_sha256 = hashlib.sha256(_json(manifest).encode()).hexdigest()
    launch = "import sys; sys.path.insert(0,'/input'); from meta_research.meter_isolation import container_main; container_main(sys.argv[1])"
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("isolation deadline elapsed before creation")
    name = f"numerai-meter-{uuid.uuid4().hex}"
    try:
        job = _docker("create", "-i", "--pull", "never", "--name", name,
                      "--label", f"numerai.isolated_sources={source_sha256}", "--network", "none", "--log-driver", "none",
                      "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--user", "65534:65534",
                      "--pids-limit", "64", "--memory", "512m", "--cpus", "1", "--tmpfs", "/tmp:rw,nosuid,nodev,size=96m",
                      "--workdir", "/tmp", "--mount", f"type=bind,source={sources},target=/input,readonly",
                      "--entrypoint", "/usr/local/bin/python", image, "-I", "-B", "-c", launch, model,
                      timeout=min(30, remaining)).stdout.strip()
        if not re.fullmatch(r"[a-f0-9]{64}", job):
            raise RuntimeError("Docker did not identify the isolated container")
    except (subprocess.SubprocessError, RuntimeError) as exc:
        existing = _listed_container(name)
        if existing is not None and existing["labels"].get("numerai.isolated_sources") == source_sha256:
            _remove(name)
        if isinstance(exc, subprocess.TimeoutExpired):
            raise TimeoutError("isolated container creation timed out") from exc
        raise
    state = {}
    try:
        inspected = _inspect(job)
        _verify_container(inspected, image, source_sha256)
        state["config"] = _boundary_config(inspected)
        yield job, manifest, state
    finally:
        state.update(_remove(job))


def run_probe(directory, image, model, *, meter=None, wire_sha256=None, timeout=60):
    """固定の合成課題を通信隔離下で実行し、ホストの使用量と照合する。"""
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("probe requires a finite positive deadline")
    if (meter is None) != (wire_sha256 is None):
        raise ValueError("metered execution requires a frozen provider input digest")
    if meter is not None and (meter.model != model or not isinstance(wire_sha256, str)
                              or not re.fullmatch(r"[a-f0-9]{64}", wire_sha256)):
        raise ValueError("meter does not match the frozen probe")
    root = Path(directory).resolve()
    deadline = time.monotonic() + timeout
    slot = GenerationSlot(uuid.uuid4().hex, PROMPT, SCHEMA, deadline, wire_sha256)
    with isolated_container(directory, image, model, deadline) as (job, manifest, state):
        digest, _, observed, admitted = isolated_observe(job, slot, model, meter=meter)
    if state["Status"] != "exited" or state["ExitCode"] != 0:
        raise ValueError("isolated probe did not exit cleanly")
    proof = {key: observed[key] for key in ("status", "interfaces", "sdk_version")}
    if admitted:
        with closing(Registry(meter.path)) as registry:
            receipt = registry.get_attempt(slot.id)
        result = receipt["result"]
        response_hash = hashlib.sha256(json.dumps([result["response_id"]], separators=(",", ":")).encode()).hexdigest()
        fields = ("input_tokens", "output_tokens", "total_tokens")
        proof.update(response_ids_sha256=observed["usage"]["response_ids_sha256"],
                     log_total=observed["usage"]["total_tokens"],
                     usage={field: observed["sdk_usage"]["total"][field] for field in fields})
        if (receipt["status"] != "succeeded" or result["status"] != "completed" or proof["response_ids_sha256"] != response_hash
                or proof["log_total"] != result["total_tokens"]
                or proof["usage"] != {field: result[field] for field in fields} or observed["answer"] != {"result": 0}):
            raise ValueError("isolated SDK usage disagrees with the host ledger")
    report = {"image": image, "sources": manifest, "wire_sha256": digest, "admitted": admitted,
              "provider_slot": slot.id if meter is not None else None,
              "container_exit_confirmed": True, "sdk": proof, "usage_complete": False}
    (root / "report.json").write_bytes((_json(report) + "\n").encode("utf-8"))
    return report
