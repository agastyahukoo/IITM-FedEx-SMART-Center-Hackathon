import os
import sys
import time
from pathlib import Path
from typing import Any

from tracer.db.health import memory_mb
from tracer.worker.budget import BudgetManager

LIMITS = (Path("/sys/fs/cgroup/memory.max"), Path("/sys/fs/cgroup/memory/memory.limit_in_bytes"))


def installed_mb() -> int:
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
    return {
        "worker_cpu_seconds": round(time.process_time() - budget.cpu_started, 2),
        "worker_peak_memory_mb": round(memory_mb()),
        **(model or {}),
    }


def machine() -> dict[str, Any]:
    cards = Path("/proc/driver/nvidia/gpus")
    return {
        "cpus": len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count(),
        "memory_mb": installed_mb(),
        "gpu": f"{len(list(cards.iterdir()))} seen by the worker"
        if cards.is_dir()
        else "none seen by the worker",
    }
