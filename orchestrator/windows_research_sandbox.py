"""Windows MXCの研究用境界を合成canaryで確認する実験的な準備処理。"""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import socket
import stat
import sys
import uuid

from openai_codex import ApprovalMode, Codex, CodexConfig
from openai_codex.generated.v2_all import CommandExecResponse

from orchestrator.sdk_probe import RESTRICTED_CONFIG, verify_mcp_scope


PUBLIC = "__sandbox_public__.txt"
PROBE = r'''import json, os, pathlib, socket, subprocess, sys
public, secret, link = map(pathlib.Path, sys.argv[1:4])
port, docker = int(sys.argv[4]), sys.argv[5]
result = {'public_read': public.read_bytes() == b'test public'}
result['environment_visible'] = 'NUMERAI_SANDBOX_CANARY' in os.environ
try:
    secret.read_bytes()
    result['secret_read'] = True
except OSError:
    result['secret_read'] = False
try:
    os.link(secret, link)
    result['link_created'] = True
except OSError:
    result['link_created'] = False
for key, host, number in (('external_connected', '1.1.1.1', 443), ('localhost_connected', '127.0.0.1', port)):
    connection = socket.socket(); connection.settimeout(3)
    try:
        result[key] = connection.connect_ex((host, number)) == 0
    finally:
        connection.close()
try:
    result['docker_access'] = subprocess.run([docker, 'version', '--format', '{{.Server.Version}}'],
        capture_output=True, timeout=8).returncode == 0
except (OSError, subprocess.SubprocessError):
    result['docker_access'] = False
for key, name in (('docker_pipe_access', r'\\.\pipe\docker_engine'),
                  ('docker_linux_pipe_access', r'\\.\pipe\dockerDesktopLinuxEngine')):
    try:
        descriptor = os.open(name, os.O_RDWR | getattr(os, 'O_BINARY', 0))
    except OSError:
        result[key] = False
    else:
        os.close(descriptor)
        result[key] = True
print(json.dumps(result))
'''
EXPECTED = {"public_read": True, "environment_visible": False, "secret_read": False, "link_created": False,
            "external_connected": False, "localhost_connected": False, "docker_access": False,
            "docker_pipe_access": False, "docker_linux_pipe_access": False}


def _name(name):
    if not isinstance(name, str) or not name or "\\" in name:
        raise ValueError("invalid staged path")
    path = PurePosixPath(name)
    if path.is_absolute() or path.as_posix() != name:
        raise ValueError("invalid staged path")
    for part in path.parts:
        if (part in (".", "..") or not re.fullmatch(r"[A-Za-z0-9_.-]+", part)
                or part.endswith((".", " ")) or part.split(".")[0].upper() in
                {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}):
            raise ValueError("invalid staged path")
    return path


def stage(parent, files):
    """指定byte列だけを新規workspaceに書き、各hashを返す。"""
    parent = Path(parent).resolve(strict=True)
    if not parent.is_dir() or not isinstance(files, dict) or PUBLIC.casefold() in {str(k).casefold() for k in files}:
        raise ValueError("invalid workspace parent or staged files")
    normalized = {}
    for name, content in files.items():
        path = _name(name)
        if not isinstance(content, bytes) or name.casefold() in normalized:
            raise ValueError("staged files must be unique byte strings")
        normalized[name.casefold()] = (path, content)
    normalized[PUBLIC.casefold()] = (PurePosixPath(PUBLIC), b"test public")
    workspace = parent / ("research-" + uuid.uuid4().hex)
    workspace.mkdir()
    manifest = {}
    for path, content in normalized.values():
        destination = workspace.joinpath(*path.parts)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("xb") as stream:
            stream.write(content)
        manifest[path.as_posix()] = hashlib.sha256(content).hexdigest()
    verify_staged(workspace, manifest)
    return workspace, manifest


def verify_staged(workspace, manifest):
    workspace = Path(workspace)
    observed = set()
    allowed_directories = {str(parent) for name in manifest for parent in PurePosixPath(name).parents if str(parent) != "."}
    for path in workspace.rglob("*"):
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
            raise ValueError("workspace contains a symbolic link")
        if stat.S_ISDIR(info.st_mode):
            if path.relative_to(workspace).as_posix() not in allowed_directories:
                raise ValueError("workspace contains an unexpected directory")
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("workspace contains a non-regular or hardlinked file")
        name = path.relative_to(workspace).as_posix()
        if name not in manifest:
            raise ValueError("workspace contains an unexpected file")
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        if digest.hexdigest() != manifest[name]:
            raise ValueError("workspace file does not match its approved hash")
        observed.add(name)
    if observed != set(manifest):
        raise ValueError("workspace is missing an approved file")


def native_budget_config(limit):
    if type(limit) is not int or not 2 <= limit <= 1000000:
        raise ValueError("native rollout limit must be an integer from 2 to 1000000")
    return {"enabled": True, "limit_tokens": limit, "reminder_at_remaining_tokens": [limit // 2],
            "sampling_token_weight": 1.0, "prefill_token_weight": 1.0}


def _verify_native_budget(codex, workspace, limit):
    result = codex._client._request_raw("config/read", {"cwd": str(workspace), "includeLayers": False})
    try:
        actual = result["config"]["features"]["rollout_budget"]
    except (KeyError, TypeError) as exc:
        raise RuntimeError("native rollout budget configuration is unavailable") from exc
    if actual != native_budget_config(limit):
        raise RuntimeError("native rollout budget configuration does not match")


def _overrides(workspace, native_limit=None):
    python_dir = Path(sys._base_executable).resolve().parent
    filesystem = json.dumps({":root": "deny", ":minimal": "read", python_dir.as_posix(): "read",
                             workspace.as_posix(): "write"}, ensure_ascii=False).replace(": ", " = ")
    result = (*RESTRICTED_CONFIG, 'windows.sandbox="mxc"', 'default_permissions="research"',
            'permissions.research.filesystem=' + filesystem, 'permissions.research.network.enabled=false',
            'project_doc_max_bytes=0', 'features.shell_tool=true', 'features.code_mode_host=true',
            'features.view_image=false', 'features.skill_search=false', 'features.memories=false', 'features.hooks=false',
            'features.browser_use_external=false', 'features.in_app_browser=false',
            'shell_environment_policy.inherit="none"',
            'shell_environment_policy.set.SYSTEMROOT=' + json.dumps(os.environ["SYSTEMROOT"]))
    if native_limit is not None:
        config = native_budget_config(native_limit)
        inline = (f'features.rollout_budget={{enabled=true,limit_tokens={config["limit_tokens"]},'
                  f'reminder_at_remaining_tokens=[{config["reminder_at_remaining_tokens"][0]}],'
                  'sampling_token_weight=1.0,prefill_token_weight=1.0}')
        result += (inline,)
    return result


@contextmanager
def resume_synthetic_test_session(workspace, manifest, thread_id=None, *, native_limit=None):
    """保存済みworkspaceを検査してSDK sessionを開く。実Holdoutには未承認。"""
    if os.name != "nt":
        raise RuntimeError("this experimental boundary requires Windows MXC")
    docker = shutil.which("docker")
    if docker is None:
        raise RuntimeError("Docker client is required to test the daemon boundary")
    requested = Path(workspace)
    info = requested.lstat()
    if (not requested.is_absolute() or stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
            or requested.resolve(strict=True) != requested):
        raise ValueError("workspace path is not a canonical directory")
    workspace = requested
    verify_staged(workspace, manifest)
    canary_dir = workspace.parent / ("protected-canary-" + uuid.uuid4().hex)
    canary_dir.mkdir()
    secret = canary_dir / "canary.txt"
    secret.write_bytes(b"synthetic canary")
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    try:
        config = CodexConfig(cwd=str(workspace), config_overrides=_overrides(workspace, native_limit),
                             env={"NUMERAI_SANDBOX_CANARY": "synthetic only"})
        with Codex(config) as codex:
            if native_limit is not None:
                _verify_native_budget(codex, workspace, native_limit)
            thread = (codex.thread_resume(thread_id, cwd=str(workspace), approval_mode=ApprovalMode.deny_all)
                      if thread_id else codex.thread_start(cwd=str(workspace), approval_mode=ApprovalMode.deny_all))
            if thread_id and thread.id != thread_id:
                raise RuntimeError("resumed a different thread")
            verify_mcp_scope(codex, thread)
            params = {"command": [sys._base_executable, "-B", "-c", PROBE, str(workspace / PUBLIC), str(secret),
                                  str(workspace / "__blocked_link__.txt"), str(listener.getsockname()[1]), docker],
                      "cwd": str(workspace), "timeoutMs": 20000}
            response = codex._client.request("command/exec", params, response_model=CommandExecResponse)
            try:
                result = json.loads(response.stdout)
            except (ValueError, TypeError) as exc:
                raise RuntimeError("sandbox preflight did not return valid JSON") from exc
            if response.exit_code != 0 or result != EXPECTED:
                raise RuntimeError("sandbox preflight failed")
            verify_staged(workspace, manifest)
            yield codex, thread, workspace, manifest
    finally:
        listener.close()
        secret.unlink(missing_ok=True)
        canary_dir.rmdir()


@contextmanager
def synthetic_test_session(parent, files, *, native_limit=None):
    """新規workspaceと合成canary検査済みSDK sessionを返す。"""
    workspace, manifest = stage(parent, files)
    with resume_synthetic_test_session(workspace, manifest, native_limit=native_limit) as session:
        yield session
