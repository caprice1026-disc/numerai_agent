"""予約済みDocker jobをネットワークなしで実行・照合する。"""

import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import time
from datetime import datetime


SUPERVISOR = """
import subprocess
import sys
import time

deadline = float(sys.argv[1])
remaining = deadline - time.time()
if remaining <= 0:
    sys.exit(124)
process = subprocess.Popen(sys.argv[2:], user=65534, group=65534, extra_groups=[], start_new_session=True)
try:
    status = process.wait(timeout=max(0, deadline - time.time()))
except subprocess.TimeoutExpired:
    sys.exit(124)
sys.exit(status)
"""


def _docker(*args, timeout=30, check=True):
    return subprocess.run(["docker", *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout, check=check)


def _inspect(name):
    listing = _docker("container", "ls", "-a", "--filter", f"name=^/{name}$", "--format", "{{.Names}}")
    if name not in listing.stdout.splitlines():
        return None
    raw = _docker("container", "inspect", name).stdout
    container = json.loads(raw)[0]
    return {"state": container["State"]["Status"], "exit_code": container["State"]["ExitCode"],
            "finished_at": container["State"]["FinishedAt"],
            "labels": container["Config"].get("Labels") or {}}


def _input_digest(directory):
    digest = hashlib.sha256()
    for path in sorted(directory.rglob("*")):
        if path.is_symlink():
            raise ValueError("input must not contain symbolic links")
        relative = path.relative_to(directory).as_posix()
        if path.is_dir():
            digest.update(json.dumps(["directory", relative], ensure_ascii=False).encode("utf-8"))
        elif path.is_file():
            file_hash = hashlib.sha256()
            with path.open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    file_hash.update(block)
            digest.update(json.dumps(["file", relative, file_hash.hexdigest()], ensure_ascii=False).encode("utf-8"))
        else:
            raise ValueError("input contains an unsupported file type")
    return digest.hexdigest()


def execute(registry, attempt_id, image_id, input_dir, output_dir, command, cpu, memory_mb, timeout_seconds,
            *, enforce_deadline=True, trusted_image_ids=None):
    """保存済みattemptを実行または再照合し、terminal resultを返す。"""
    attempt = registry.get_attempt(attempt_id)
    name = attempt["external_job_id"]
    if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", name):
        raise ValueError("invalid container name")
    if not isinstance(image_id, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
        raise ValueError("image must be a local immutable image ID")
    path = Path(input_dir).resolve(strict=True)
    output = Path(output_dir).resolve(strict=True)
    if (not path.is_dir() or not output.is_dir() or "," in str(path) or "," in str(output)
            or path == output or path in output.parents or output in path.parents):
        raise ValueError("input and output must be separate directories whose paths contain no comma")
    if (not isinstance(command, list) or not command
            or any(not isinstance(arg, str) or not arg for arg in command)):
        raise ValueError("command must be a non-empty list of strings")
    if type(cpu) not in (int, float) or not math.isfinite(cpu) or cpu <= 0:
        raise ValueError("cpu must be positive and finite")
    if type(memory_mb) is not int or memory_mb <= 0 or type(timeout_seconds) is not int or timeout_seconds <= 0:
        raise ValueError("memory and timeout must be positive integers")
    if type(enforce_deadline) is not bool:
        raise ValueError("enforce_deadline must be a boolean")
    entrypoint = []
    if enforce_deadline:
        if not isinstance(trusted_image_ids, (list, tuple)) or image_id not in trusted_image_ids:
            raise ValueError("deadline supervision requires an explicitly trusted image")
        image = json.loads(_docker("image", "inspect", image_id).stdout)[0]
        configuration = image.get("Config", {})
        if configuration.get("Volumes"):
            raise ValueError("trusted image must not declare writable volumes")
        unsafe_environment = {"LD_PRELOAD", "LD_LIBRARY_PATH", "LD_AUDIT"}
        if any(item.partition("=")[0] in unsafe_environment for item in configuration.get("Env", [])):
            raise ValueError("trusted image must not alter dynamic loader configuration")
        entrypoint = configuration.get("Entrypoint") or []
        if not isinstance(entrypoint, list) or any(not isinstance(arg, str) or not arg for arg in entrypoint):
            raise ValueError("image entrypoint is invalid")
    spec = {"runner_spec_version": 3, "image": image_id, "input": str(path), "input_sha256": _input_digest(path),
            "output": str(output), "command": command, "cpu": cpu,
            "memory_mb": memory_mb, "timeout_seconds": timeout_seconds}
    if enforce_deadline:
        spec.update({"runner_spec_version": 6, "enforce_deadline": True,
                     "supervisor_sha256": hashlib.sha256(SUPERVISOR.encode("utf-8")).hexdigest()})
    fingerprint = hashlib.sha256(json.dumps(spec, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    if attempt["status"] not in ("reserved", "running"):
        if not attempt["result"] or attempt["result"].get("spec_sha256") != fingerprint:
            raise ValueError("finished attempt does not match requested configuration")
        return attempt["result"]

    owns_launch = False
    deadline = datetime.fromisoformat(attempt["created_at"]).timestamp() + timeout_seconds
    if attempt["status"] == "reserved":
        owns_launch = registry.start_attempt(attempt_id, name)
        if owns_launch and deadline <= time.time():
            result = {"spec_sha256": fingerprint, "exit_code": None, "timed_out": True}
            registry.finish_attempt(attempt_id, "interrupted", result)
            return result
    if owns_launch:
        privileges = (["--user", "0:0", "--cap-add", "SETUID", "--cap-add", "SETGID", "--cap-add", "KILL",
                       "--no-healthcheck", "--entrypoint", "/usr/local/bin/python"] if enforce_deadline else ["--user", "65534:65534"])
        container_command = (["-I", "-c", SUPERVISOR, str(deadline), *entrypoint, *command] if enforce_deadline else command)
        created = _docker(
            "create", "--name", name, "--label", f"numerai.spec_sha256={fingerprint}",
            "--label", f"numerai.attempt_id={attempt_id}",
            "--network", "none", "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--tmpfs", "/tmp:rw,nosuid,nodev,size=64m",
            "--env", "OMP_NUM_THREADS=1", "--env", "OPENBLAS_NUM_THREADS=1", "--env", "MKL_NUM_THREADS=1",
            "--env", "NUMEXPR_NUM_THREADS=1", "--env", "MPLCONFIGDIR=/tmp/matplotlib",
            "--pids-limit", "32", "--memory", f"{memory_mb}m", "--cpus", str(cpu), *privileges,
            "--mount", f"type=bind,source={path},target=/input,readonly",
            "--mount", f"type=bind,source={output},target=/output", image_id, *container_command, check=False,
        )
        if created.returncode != 0 and _inspect(name) is None:
            raise RuntimeError("container creation failed; attempt requires reconciliation")

    container = _inspect(name)
    if container is None:
        raise RuntimeError("started attempt has no container; execution state is unknown")
    if (container["labels"].get("numerai.spec_sha256") != fingerprint
            or container["labels"].get("numerai.attempt_id") != attempt_id):
        raise ValueError("container configuration fingerprint does not match")
    if container["state"] == "created" and not owns_launch:
        raise RuntimeError("container was created but launch status is uncertain; reconciliation required")
    if container["state"] == "created" and deadline <= time.time():
        result = {"spec_sha256": fingerprint, "exit_code": None, "timed_out": True}
        registry.finish_attempt(attempt_id, "interrupted", result)
        return result
    if container["state"] == "created":
        _docker("start", name, check=False)
        container = _inspect(name)
    if container is None or container["state"] not in ("running", "exited"):
        raise RuntimeError("container did not start or is in an unexpected state")
    timed_out = False
    if container["state"] == "running":
        try:
            remaining = deadline - time.time()
            if remaining <= 0:
                raise subprocess.TimeoutExpired("docker wait", timeout_seconds)
            _docker("wait", name, timeout=remaining)
        except subprocess.TimeoutExpired:
            timed_out = True
            _docker("stop", "--time", "1", name, timeout=15)
        container = _inspect(name)
    if container is None or container["state"] != "exited":
        raise RuntimeError("container termination was not confirmed")
    finished_at = re.sub(r"(\.\d{6})\d+(Z|[+-]\d{2}:\d{2})$", r"\1\2", container["finished_at"])
    finished = datetime.fromisoformat(finished_at.replace("Z", "+00:00")).timestamp()
    timed_out = timed_out or finished > deadline
    result = {"spec_sha256": fingerprint, "exit_code": container["exit_code"], "timed_out": timed_out}
    status = "interrupted" if timed_out else ("succeeded" if container["exit_code"] == 0 else "failed")
    registry.finish_attempt(attempt_id, status, result)
    return result
