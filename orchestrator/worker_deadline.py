"""SDK を起動する前に試行プロセスを登録し、ローカルの期限を強制する。"""

from contextlib import nullcontext
import ctypes
from ctypes import wintypes
import os
import signal
import subprocess
import time


class _BasicLimits(ctypes.Structure):
    _fields_ = [("process_time_limit", ctypes.c_longlong), ("job_time_limit", ctypes.c_longlong),
                ("flags", wintypes.DWORD), ("min_working_set", ctypes.c_size_t),
                ("max_working_set", ctypes.c_size_t), ("process_limit", wintypes.DWORD),
                ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD), ("scheduling", wintypes.DWORD)]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [("basic", _BasicLimits), ("io_counters", ctypes.c_ulonglong * 6),
                ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
                ("peak_process_memory", ctypes.c_size_t), ("peak_job_memory", ctypes.c_size_t)]


class _Accounting(ctypes.Structure):
    _fields_ = [("times", ctypes.c_longlong * 4), ("page_faults", wintypes.DWORD),
                ("total_processes", wintypes.DWORD), ("active_processes", wintypes.DWORD),
                ("terminated_processes", wintypes.DWORD)]


class _WindowsJob:
    def __init__(self):
        self.api = ctypes.WinDLL("kernel32", use_last_error=True)
        for name, result, args in (
                ("CreateJobObjectW", wintypes.HANDLE, (ctypes.c_void_p, wintypes.LPCWSTR)),
                ("SetInformationJobObject", wintypes.BOOL, (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)),
                ("QueryInformationJobObject", wintypes.BOOL, (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                                              wintypes.DWORD, ctypes.c_void_p)),
                ("AssignProcessToJobObject", wintypes.BOOL, (wintypes.HANDLE, wintypes.HANDLE)),
                ("TerminateJobObject", wintypes.BOOL, (wintypes.HANDLE, wintypes.UINT)),
                ("CloseHandle", wintypes.BOOL, (wintypes.HANDLE,))):
            function = getattr(self.api, name)
            function.restype = result
            function.argtypes = args

    def __enter__(self):
        self.handle = self.api.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = _ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.api.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            error = ctypes.WinError(ctypes.get_last_error())
            self.api.CloseHandle(self.handle)
            raise error
        return self

    def attach(self, process):
        if not self.api.AssignProcessToJobObject(self.handle, int(process._handle)):
            raise ctypes.WinError(ctypes.get_last_error())

    def _active(self):
        info = _Accounting()
        if not self.api.QueryInformationJobObject(self.handle, 1, ctypes.byref(info), ctypes.sizeof(info), None):
            raise ctypes.WinError(ctypes.get_last_error())
        return info.active_processes

    def __exit__(self, *_):
        try:
            if self._active() and not self.api.TerminateJobObject(self.handle, 1):
                raise ctypes.WinError(ctypes.get_last_error())
            until = time.monotonic() + 5
            while self._active():
                if time.monotonic() >= until:
                    raise RuntimeError("could not confirm the trial job stopped")
                time.sleep(0.01)
        finally:
            self.api.CloseHandle(self.handle)


def run_deadlined(command, deadline):
    """Run a trusted worker which waits for one start byte before running the trial."""
    process = None
    windows = os.name == "nt"
    if time.monotonic() >= deadline:
        raise TimeoutError("local trial deadline elapsed")
    try:
        with (_WindowsJob() if windows else nullcontext()) as job:
            process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, bufsize=0, start_new_session=not windows,
                                       creationflags=subprocess.CREATE_NO_WINDOW if windows else 0)
            if job is not None:
                job.attach(process)
            try:
                if time.monotonic() >= deadline:
                    raise TimeoutError("local trial deadline elapsed")
                process.stdin.write(b"1")
                process.stdin.close()
                status = process.wait(timeout=max(0, deadline - time.monotonic()))
            except BaseException:
                if not windows and process.returncode is None:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                raise
            if status != 0:
                raise RuntimeError(f"trial worker exited with status {status}")
        if time.monotonic() >= deadline:
            raise TimeoutError("local trial deadline elapsed")
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError("local trial deadline elapsed") from exc
    finally:
        if process is not None:
            process.stdin.close()
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
