"""SDK のネットワークを切り、固定の合成課題をホストの計測器へ渡す。"""

from contextlib import closing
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

from openai_codex import ApprovalMode, Codex, CodexConfig, Sandbox

from meta_research.response_meter import (BudgetRefused, GenerationSlot, LOCAL_PROVIDER, _payload,
                                         metered_endpoint, provider_environment, provider_overrides)
from orchestrator.container_runner import _docker
from orchestrator.sdk_probe import RESTRICTED_CONFIG, SCHEMA, run_turn, verify_mcp_scope
from orchestrator.thread_usage import collect_tree
from registry.store import Registry, _json


PROMPT = 'Return {"result":0} for this isolated synthetic transport check.'
SDK_VERSION = "0.174.0"
FRAME_LIMIT = 6 * 1024 * 1024
SOURCES = ("meta_research/meter_isolation.py", "meta_research/response_meter.py", "orchestrator/container_runner.py",
           "orchestrator/budget.py", "orchestrator/sdk_probe.py", "orchestrator/thread_usage.py", "registry/store.py")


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
    workspace = Path("/tmp/numerai-sdk-proof")
    workspace.mkdir()
    home = workspace / "home"
    home.mkdir()
    relay = _Relay()
    with metered_endpoint(relay) as url:
        options = provider_overrides(RESTRICTED_CONFIG + ("features.shell_tool=false", "project_doc_max_bytes=0"), model, url)
        with Codex(CodexConfig(cwd=str(workspace), config_overrides=options, env=provider_environment(home))) as codex:
            thread = codex.thread_start(model=model, model_provider=LOCAL_PROVIDER, cwd=str(workspace),
                                        sandbox=Sandbox.read_only, approval_mode=ApprovalMode.deny_all,
                                        config={"model_reasoning_effort": "low"})
            verify_mcp_scope(codex, thread)
            runtime = thread.read().thread
            if runtime.cli_version != SDK_VERSION or runtime.model_provider != LOCAL_PROVIDER or runtime.model != model:
                raise ValueError("SDK runtime differs from the frozen container configuration")
            try:
                result = run_turn(thread, PROMPT, timeout_seconds=45)
            except RuntimeError:
                if not relay.refused:
                    raise
                proof = {"status": "refused", "interfaces": names, "sdk_version": runtime.cli_version}
            else:
                if result.status.value != "completed" or json.loads(result.final_response) != {"result": 0} or result.usage is None:
                    raise ValueError("isolated SDK did not complete the fixed synthetic task")
                usage = collect_tree(codex, [thread.id], home / "sessions", max_threads=1)
                fields = ("input_tokens", "output_tokens", "total_tokens")
                proof = {"status": "observed", "interfaces": names, "sdk_version": runtime.cli_version,
                         "usage": {field: getattr(result.usage.total, field) for field in fields},
                         "response_ids_sha256": usage["response_ids_sha256"], "log_total": usage["total_tokens"]}
    _send(sys.stdout.buffer, {"kind": "result", "proof": proof})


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


def _stop(job):
    _docker("stop", "--time", "0", job, timeout=15, check=False)


def _session(job, deadline, meter, slot, model):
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
        request = _decode(frames.get(timeout=max(0, deadline - time.monotonic())))
        if set(request) != {"kind", "body"} or request["kind"] != "request":
            raise ValueError("the container did not send the fixed generation request")
        counted, _ = _payload(request["body"], model, meter.output_limit if meter is not None else 16)
        wire_sha256 = hashlib.sha256(_json(counted).encode()).hexdigest()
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
        if set(result) != {"kind", "proof"} or result["kind"] != "result":
            raise ValueError("the container did not return the isolated proof")
        if frames.get(timeout=max(0, deadline - time.monotonic())) != b"":
            raise ValueError("the container emitted an unexpected extra frame")
        if attached.wait(timeout=max(0, deadline - time.monotonic())) != 0 or time.monotonic() >= deadline:
            raise RuntimeError("isolated SDK did not exit within its deadline")
        return wire_sha256, result["proof"], reply["kind"] == "response"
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


def run_probe(directory, image, model, *, meter=None, wire_sha256=None, timeout=60):
    """固定の合成課題を通信隔離下で実行し、ホストの使用量と照合する。"""
    if (not isinstance(image, str) or not re.fullmatch(r"sha256:[a-f0-9]{64}", image)
            or not isinstance(model, str) or not model):
        raise ValueError("probe requires a fixed local image ID and model")
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("probe requires a finite positive deadline")
    if (meter is None) != (wire_sha256 is None):
        raise ValueError("metered execution requires a frozen provider input digest")
    if meter is not None and (meter.model != model or not isinstance(wire_sha256, str)
                              or not re.fullmatch(r"[a-f0-9]{64}", wire_sha256)):
        raise ValueError("meter does not match the frozen probe")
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
    deadline = time.monotonic() + timeout
    slot = GenerationSlot(uuid.uuid4().hex, PROMPT, SCHEMA, deadline, wire_sha256)
    launch = "import sys; sys.path.insert(0,'/input'); from meta_research.meter_isolation import container_main; container_main(sys.argv[1])"
    job = _docker("create", "-i", "--pull", "never", "--name", f"numerai-meter-{slot.id}",
                  "--label", f"numerai.isolated_sources={source_sha256}", "--network", "none", "--log-driver", "none",
                  "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--user", "65534:65534",
                  "--pids-limit", "64", "--memory", "512m", "--cpus", "1", "--tmpfs", "/tmp:rw,nosuid,nodev,size=96m",
                  "--workdir", "/tmp", "--mount", f"type=bind,source={sources},target=/input,readonly",
                  "--entrypoint", "/usr/local/bin/python", image, "-I", "-B", "-c", launch, model, timeout=30).stdout.strip()
    if not re.fullmatch(r"[a-f0-9]{64}", job):
        raise RuntimeError("Docker did not identify the probe container")
    try:
        _verify_container(_inspect(job), image, source_sha256)
        digest, proof, admitted = _session(job, deadline, meter, slot, model)
    finally:
        state = _inspect(job)["State"]
        if state["Status"] == "running":
            _stop(job)
            state = _inspect(job)["State"]
        if state["Status"] not in {"created", "exited"}:
            raise RuntimeError("Docker probe termination was not established")
        _docker("rm", job, timeout=10)
    expected = "observed" if admitted else "refused"
    if (state["Status"] != "exited" or state["ExitCode"] != 0 or proof["status"] != expected
            or proof["interfaces"] != ["lo"] or proof["sdk_version"] != SDK_VERSION):
        raise ValueError("container proof differs from the authorized trial")
    if admitted:
        with closing(Registry(meter.path)) as registry:
            receipt = registry.get_attempt(slot.id)
        result = receipt["result"]
        response_hash = hashlib.sha256(json.dumps([result["response_id"]], separators=(",", ":")).encode()).hexdigest()
        if (receipt["status"] != "succeeded" or result["status"] != "completed" or proof["response_ids_sha256"] != response_hash
                or proof["log_total"] != result["total_tokens"]
                or proof["usage"] != {field: result[field] for field in ("input_tokens", "output_tokens", "total_tokens")}):
            raise ValueError("isolated SDK usage disagrees with the host ledger")
    report = {"image": image, "sources": manifest, "wire_sha256": digest, "admitted": admitted,
              "provider_slot": slot.id if meter is not None else None,
              "container_exit_confirmed": True, "sdk": proof, "usage_complete": False}
    (root / "report.json").write_bytes((_json(report) + "\n").encode("utf-8"))
    return report
