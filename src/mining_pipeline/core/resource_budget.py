"""Bound process concurrency by available memory as well as CPU count."""

import os
from pathlib import Path


def available_memory_bytes():
    """The physical memory available now."""
    return _memory()[1]


def admissible_memory_bytes():
    """The memory new work may take now: the smaller of the physical memory available and the
    commit the system has left.

    Windows refuses an allocation once the system's commit charge reaches its limit (physical
    memory plus page file), however much physical memory is free, so a process that physical
    memory alone admits can still fail to allocate when other processes have committed memory
    they have not yet touched. Linux enforces its commit limit only under strict overcommit, so
    elsewhere the physical memory available decides.
    """

    _total, available, commit = _memory()
    return available if commit is None else min(available, commit)


def total_memory_bytes():
    """Installed physical memory, which unlike the available amount is the same on every run."""
    return _memory()[0]


def _memory() -> tuple[int, int, int | None]:
    """Installed and available physical memory, and the commit left where the system enforces
    a commit limit (None where it does not)."""

    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class Status(ctypes.Structure):
            _fields_ = [
                ("length", wintypes.DWORD),
                ("load", wintypes.DWORD),
                *[
                    (name, ctypes.c_ulonglong)
                    for name in (
                        "total",
                        "available",
                        "page_total",
                        "page_available",
                        "virtual_total",
                        "virtual_available",
                        "extended",
                    )
                ],
            ]

        status = Status()
        status.length = ctypes.sizeof(status)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            raise OSError("cannot inspect available physical memory")
        # ullAvailPageFile is the commit this process may still make: the system's commit limit
        # less its commit charge, or this process's job limit where that is lower.
        return int(status.total), int(status.available), int(status.page_available)
    values = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
    total = int(values["MemTotal"].split()[0]) * 1024
    available = int(values["MemAvailable"].split()[0]) * 1024
    limit, used = Path("/sys/fs/cgroup/memory.max"), Path("/sys/fs/cgroup/memory.current")
    if limit.is_file() and used.is_file() and limit.read_text().strip() != "max":
        total = min(total, int(limit.read_text()))
        available = min(available, max(0, int(limit.read_text()) - int(used.read_text())))
    commit = None
    overcommit = Path("/proc/sys/vm/overcommit_memory")
    if overcommit.is_file() and overcommit.read_text().strip() == "2":
        committed = int(values["Committed_AS"].split()[0]) * 1024
        commit = max(0, int(values["CommitLimit"].split()[0]) * 1024 - committed)
    return total, available, commit


def private_memory_bytes(*, peak: bool = False) -> int:
    """This process's private memory, or with ``peak`` the most it has held: its commit charge
    on Windows, its anonymous resident memory (peak: its peak resident memory) elsewhere.

    Not its working set, which Windows trims from an idle process: as the Nudengiin Khar
    licence-wide ensemble started (18 November 2026) the running process's working set read
    1.09 GB, while each worker then held about 9.2 GB private.
    """

    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("page_faults", wintypes.DWORD),
                *[
                    (name, ctypes.c_size_t)
                    for name in (
                        "peak_working_set",
                        "working_set",
                        "quota_peak_paged_pool",
                        "quota_paged_pool",
                        "quota_peak_non_paged_pool",
                        "quota_non_paged_pool",
                        "pagefile",
                        "peak_pagefile",
                    )
                ],
            ]

        counters = Counters()
        counters.cb = ctypes.sizeof(counters)
        current = ctypes.windll.kernel32.GetCurrentProcess
        current.restype = wintypes.HANDLE
        query = ctypes.windll.psapi.GetProcessMemoryInfo
        query.argtypes = (wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD)
        query.restype = wintypes.BOOL
        if not query(current(), ctypes.byref(counters), counters.cb):
            raise OSError("cannot inspect this process's memory")
        return int(counters.peak_pagefile if peak else counters.pagefile)
    field = "VmHWM:" if peak else "RssAnon:"
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith(field):
            return int(line.split()[1]) * 1024
    raise OSError("cannot inspect this process's memory")


def memory_limited_workers(requested, bytes_per_worker, *, available=None):
    """The workers, at most ``requested``, that 60 % of ``available`` holds, which is by default
    the memory new work may take (``admissible_memory_bytes``)."""

    if requested < 1 or bytes_per_worker <= 0:
        raise ValueError("positive worker count and memory estimate required")
    available = admissible_memory_bytes() if available is None else available
    budget = int(available * 0.6)
    if bytes_per_worker > budget:
        raise MemoryError(
            f"one task needs approximately {bytes_per_worker / 1024**3:.2f} GiB; current worker budget is {budget / 1024**3:.2f} GiB"
        )
    return min(requested, max(1, budget // bytes_per_worker))
