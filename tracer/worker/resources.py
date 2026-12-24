import os
import sys
import time
from pathlib import Path
from typing import Any

from tracer.worker.budget import BudgetManager

LIMITS = (Path("/sys/fs/cgroup/memory.max"), Path("/sys/fs/cgroup/memory/memory.limit_in_bytes"))


def memory_mb() -> int:
    if sys.platform == "win32":
        import ctypes

        status = (ctypes.c_ulonglong * 8)()
        status[0] = ctypes.sizeof(status)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            raise ctypes.WinError()
        return round(status[1] / 2**20)
    total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    for path in LIMITS:
        if path.is_file() and (text := path.read_text().strip()).isdigit():
            total = min(total, int(text))
    return round(total / 2**20)


def used(budget: BudgetManager, model: dict[str, float] | None) -> dict[str, Any]:
    if sys.platform == "win32":
        import ctypes

        counters = (ctypes.c_size_t * 10)()
        size = 8 + 8 * ctypes.sizeof(ctypes.c_size_t)
        counters[0] = size
        handle = ctypes.c_void_p(-1)
        if not ctypes.windll.psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), size):
            raise ctypes.WinError()
        peak_mb = round(counters[8 // ctypes.sizeof(ctypes.c_size_t)] / 2**20)
    else:
        import resource

        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        peak_mb = round(peak / (2**20 if sys.platform == "darwin" else 2**10))
    return {
        "worker_cpu_seconds": round(time.process_time() - budget.cpu_started, 2),
        "worker_peak_memory_mb": peak_mb,
        **(model or {}),
    }


def machine() -> dict[str, Any]:
    cards = Path("/proc/driver/nvidia/gpus")
    return {
        "cpus": len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count(),
        "memory_mb": memory_mb(),
        "gpu": f"{len(list(cards.iterdir()))} seen by the worker"
        if cards.is_dir()
        else "none seen by the worker",
    }
