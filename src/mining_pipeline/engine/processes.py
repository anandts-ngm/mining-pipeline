"""Operating-system processes: whether one still runs, a command's peak memory, a detached start.

The execution lock records the process that holds it, and the run chain starts each step as a
process of its own and records its peak memory. The standard library answers neither question on
Windows, so there they are read from the Win32 API through ctypes. Elsewhere a process's existence
is read with a null signal and a command's peak from the resources reported when it is waited for.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path
from typing import Any

#: Windows reuses process ids, so after a restart the id a lock recorded can belong to an unrelated
#: process. That process was created after the lock was taken; the true owner was created before
#: it, as it creates its process and then takes the lock. The slack absorbs clock rounding.
_OWNER_CREATION_SLACK = timedelta(seconds=2)

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_TERMINATE = 0x0001
_PROCESS_SUSPEND_RESUME = 0x0800
_ERROR_ACCESS_DENIED = 5
_STILL_ACTIVE = 259
_CREATE_SUSPENDED = 0x00000004
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_FILETIME_EPOCH = datetime(1601, 1, 1, tzinfo=UTC)


@dataclass(frozen=True)
class Finished:
    """How a tracked command ended."""

    exit_code: int
    #: The most memory the command and every process it started held at once (committed memory on
    #: Windows, resident memory elsewhere); None where it could not be measured.
    peak_memory_bytes: int | None


@cache
def _win32() -> tuple[Any, Any, Any]:
    """kernel32, ntdll and the job-information structure, with typed signatures."""

    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ntdll = ctypes.WinDLL("ntdll")
    handle, dword = wintypes.HANDLE, wintypes.DWORD
    filetime = ctypes.POINTER(wintypes.FILETIME)
    signatures = {
        "OpenProcess": (handle, (dword, wintypes.BOOL, dword)),
        "CloseHandle": (wintypes.BOOL, (handle,)),
        "GetExitCodeProcess": (wintypes.BOOL, (handle, ctypes.POINTER(dword))),
        "GetProcessTimes": (wintypes.BOOL, (handle, filetime, filetime, filetime, filetime)),
        "CreateJobObjectW": (handle, (wintypes.LPVOID, wintypes.LPCWSTR)),
        "AssignProcessToJobObject": (wintypes.BOOL, (handle, handle)),
        "QueryInformationJobObject": (
            wintypes.BOOL,
            (handle, ctypes.c_int, wintypes.LPVOID, dword, ctypes.POINTER(dword)),
        ),
    }
    for name, (restype, argtypes) in signatures.items():
        function = getattr(kernel32, name)
        function.restype, function.argtypes = restype, argtypes
    ntdll.NtResumeProcess.restype = ctypes.c_long
    ntdll.NtResumeProcess.argtypes = (handle,)

    class BasicLimits(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", dword),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", dword),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", dword),
            ("SchedulingClass", dword),
        ]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", BasicLimits),
            ("IoInfo", ctypes.c_uint64 * 6),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    return kernel32, ntdll, ExtendedLimits


def process_running(pid: int, *, owner_since: datetime | None = None) -> bool:
    """Whether process ``pid`` runs and, given ``owner_since``, could have recorded itself then.

    ``owner_since`` is when the process wrote its id (a lock's acquisition time). A running
    process created after that time has only been given a reused id, so it does not count.
    """

    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        kernel32 = _win32()[0]
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            # A process of another user cannot be opened, but it exists.
            return ctypes.get_last_error() == _ERROR_ACCESS_DENIED
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            if code.value != _STILL_ACTIVE:
                return False
            if owner_since is None:
                return True
            # Creation, exit, kernel and user times; only the first is read.
            times = [wintypes.FILETIME() for _ in range(4)]
            if not kernel32.GetProcessTimes(handle, *(ctypes.byref(item) for item in times)):
                return True
            ticks = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
            started = _FILETIME_EPOCH + timedelta(microseconds=ticks // 10)
            return started <= _aware(owner_since) + _OWNER_CREATION_SLACK
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def run_tracked(
    argv: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    stdout: Path,
    stderr: Path,
    poll_seconds: float,
    on_poll: Callable[[int | None], None] | None = None,
) -> Finished:
    """Run ``argv`` to its end with its output appended to files, measuring its peak memory.

    The command runs in a process group of its own, so an interrupt sent to the caller's console
    does not reach it. ``on_poll`` is called every ``poll_seconds`` with the peak so far.
    """

    stdout.parent.mkdir(parents=True, exist_ok=True)
    stderr.parent.mkdir(parents=True, exist_ok=True)
    with stdout.open("ab") as out, stderr.open("ab") as err:
        if sys.platform == "win32":
            return _run_in_job(argv, cwd, env, out, err, poll_seconds, on_poll)
        return _run_waited(argv, cwd, env, out, err, poll_seconds, on_poll)


def _run_in_job(argv, cwd, env, out, err, poll_seconds, on_poll) -> Finished:
    """Windows: the command runs inside a job object, whose accounting holds the peak commit of
    the command and every process it starts (the virtual environment's launcher starts the real
    interpreter as its child, and the interpreter may start workers).

    The command is created suspended and resumed only once it is in the job, so no child can be
    started outside it.
    """

    import ctypes

    kernel32, ntdll, limits = _win32()
    job = kernel32.CreateJobObjectW(None, None)
    process = subprocess.Popen(
        list(argv),
        cwd=cwd,
        env=dict(env),
        stdin=subprocess.DEVNULL,
        stdout=out,
        stderr=err,
        creationflags=_CREATE_SUSPENDED | subprocess.CREATE_NEW_PROCESS_GROUP,
    )
    measured = False
    try:
        access = _PROCESS_SET_QUOTA | _PROCESS_TERMINATE | _PROCESS_SUSPEND_RESUME
        handle = kernel32.OpenProcess(access, False, process.pid)
        if not handle:
            raise OSError(f"cannot open the started process {process.pid}")
        try:
            measured = bool(job) and bool(kernel32.AssignProcessToJobObject(job, handle))
            if ntdll.NtResumeProcess(handle) != 0:
                raise OSError(f"cannot resume the started process {process.pid}")
        finally:
            kernel32.CloseHandle(handle)
    except BaseException:
        process.kill()
        process.wait()
        if job:
            kernel32.CloseHandle(job)
        raise

    def peak() -> int | None:
        if not measured:
            return None
        info = limits()
        if not kernel32.QueryInformationJobObject(
            job,
            _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info),
            None,
        ):
            return None
        return int(info.PeakJobMemoryUsed)

    try:
        while True:
            try:
                code = process.wait(timeout=poll_seconds)
                break
            except subprocess.TimeoutExpired:
                if on_poll is not None:
                    on_poll(peak())
        return Finished(code, peak())
    finally:
        if job:
            kernel32.CloseHandle(job)


def _run_waited(argv, cwd, env, out, err, poll_seconds, on_poll) -> Finished:
    """Elsewhere: the peak is the resident maximum reported when the command is waited for."""

    if sys.platform == "win32":
        raise RuntimeError("Windows commands run in a job object")
    process = subprocess.Popen(
        list(argv),
        cwd=cwd,
        env=dict(env),
        stdin=subprocess.DEVNULL,
        stdout=out,
        stderr=err,
        start_new_session=True,
    )
    last_poll = time.monotonic()
    while True:
        pid, status, usage = os.wait4(process.pid, os.WNOHANG)
        if pid:
            break
        time.sleep(min(1.0, poll_seconds))
        if on_poll is not None and time.monotonic() - last_poll >= poll_seconds:
            last_poll = time.monotonic()
            on_poll(None)
    process.returncode = code = os.waitstatus_to_exitcode(status)
    # Linux reports kilobytes, macOS bytes.
    scale = 1 if sys.platform == "darwin" else 1024
    return Finished(code, int(usage.ru_maxrss) * scale or None)


def start_detached(argv: Sequence[str], *, cwd: Path, env: Mapping[str, str], output: Path) -> int:
    """Start ``argv`` so that it outlives the caller and its console; return its process id.

    On Windows it gets a console of its own whose window is hidden: the processes it starts
    inherit that console, so none of them opens a window, and closing the caller's console does
    not end it. It leaves the caller's job object where that job allows it, so a terminal that
    ends its job's processes on exit does not end it.
    """

    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("ab") as stream:
        options: dict[str, Any] = {
            "cwd": cwd,
            "env": dict(env),
            "stdin": subprocess.DEVNULL,
            "stdout": stream,
            "stderr": stream,
        }
        if sys.platform != "win32":
            return subprocess.Popen(list(argv), start_new_session=True, **options).pid
        hidden = subprocess.STARTUPINFO(
            dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=subprocess.SW_HIDE
        )
        flags = subprocess.CREATE_NEW_CONSOLE | subprocess.CREATE_NEW_PROCESS_GROUP
        try:
            return subprocess.Popen(
                list(argv),
                creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB,
                startupinfo=hidden,
                **options,
            ).pid
        except OSError as exc:
            if getattr(exc, "winerror", None) != _ERROR_ACCESS_DENIED:
                raise
            # The caller's job forbids leaving it.
            return subprocess.Popen(
                list(argv), creationflags=flags, startupinfo=hidden, **options
            ).pid


#: Windows' execution-state flags: keep the system out of idle sleep until the state is reset.
_ES_CONTINUOUS, _ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001


@contextmanager
def keep_awake() -> Iterator[None]:
    """Keep Windows out of idle sleep while the block runs, as a chain of runs left overnight
    needs: on 17 November 2026 the workstation slept for idleness as a chain's step began and
    paused it for 12.6 hours. The request is the calling thread's (``SetThreadExecutionState``)
    and ends with the block; the display may still turn off. Elsewhere it does nothing."""

    if sys.platform != "win32":
        yield
        return
    import ctypes

    kernel32 = ctypes.windll.kernel32
    kernel32.SetThreadExecutionState(_ES_CONTINUOUS | _ES_SYSTEM_REQUIRED)
    try:
        yield
    finally:
        kernel32.SetThreadExecutionState(_ES_CONTINUOUS)
