from dataclasses import dataclass
from typing import Literal

from tracer.manager.catalog import CatalogEntry
from tracer.manager.probe import Hardware

Verdict = Literal["gpu", "cpu", "wont_fit"]
RANK = {"gpu": 2, "cpu": 1, "wont_fit": 0}
OVERHEAD = 1.2
DISK_MARGIN = 1.05
UNKNOWN_KV_KIB_PER_GB = 28.0


@dataclass(frozen=True)
class Fit:
    verdict: Verdict
    estimate_gb: float
    explanation: str
    disk_ok: bool
    disk_needed_gb: float


def context_cache_gb(kv_kib_per_token: float, num_ctx: int) -> float:
    return kv_kib_per_token * num_ctx / 1024 / 1024


def kv_for_size(size_gb: float) -> float:
    return size_gb * UNKNOWN_KV_KIB_PER_GB


def estimate_gb(size_gb: float, kv_kib_per_token: float, num_ctx: int) -> float:
    return round(size_gb * OVERHEAD + context_cache_gb(kv_kib_per_token, num_ctx), 2)


def assess(
    size_gb: float, kv_kib_per_token: float, hardware: Hardware, num_ctx: int, installed: bool = False
) -> Fit:
    needed = estimate_gb(size_gb, kv_kib_per_token, num_ctx)
    cache = round(context_cache_gb(kv_kib_per_token, num_ctx), 1)
    basis = f"Needs about {needed:.1f} GB ({size_gb:.1f} GB model x 1.2 plus {cache} GB context cache)."
    gpu = hardware.best_gpu()
    gpu_free = gpu.vram_free_mb / 1024 if gpu else 0.0
    if gpu and needed <= gpu_free:
        verdict: Verdict = "gpu"
        explanation = f"{basis} Your GPU has {gpu_free:.1f} GB free."
    elif needed <= hardware.ram_free_gb:
        verdict = "cpu"
        reason = (
            f"it does not fit the {gpu_free:.1f} GB of free GPU memory" if gpu else "there is no usable GPU"
        )
        explanation = f"{basis} It runs on the CPU, slower, because {reason}. {hardware.ram_free_gb:.1f} GB RAM is free."
    else:
        verdict = "wont_fit"
        explanation = f"{basis} Only {hardware.ram_free_gb:.1f} GB RAM" + (
            f" and {gpu_free:.1f} GB GPU memory are free." if gpu else " is free."
        )
    disk_needed = 0.0 if installed else round(size_gb * DISK_MARGIN, 1)
    return Fit(verdict, needed, explanation, installed or disk_needed <= hardware.disk_free_gb, disk_needed)


def rank_key(verdict: Verdict, quality: int, size_gb: float) -> tuple[int, int, float]:
    return (-RANK[verdict], -quality, size_gb)


@dataclass(frozen=True)
class Scored:
    entry: CatalogEntry
    fit: Fit


def score(entries: list[CatalogEntry], hardware: Hardware, num_ctx: int, installed: set[str]) -> list[Scored]:
    scored = [
        Scored(e, assess(e.size_gb, e.kv_kib_per_token, hardware, num_ctx, e.name in installed))
        for e in entries
    ]
    return sorted(scored, key=lambda s: rank_key(s.fit.verdict, s.entry.quality, s.entry.size_gb))


def recommend(scored: list[Scored]) -> dict[str, str | None]:
    fitting = [s for s in scored if s.fit.verdict != "wont_fit" and s.fit.disk_ok and s.entry.eval_suitable]
    if not fitting:
        return {"best": None, "faster": None, "higher_quality": None}
    best = fitting[0]
    faster = min(
        (s for s in fitting if s.entry.id != best.entry.id and s.entry.size_gb < best.entry.size_gb),
        key=lambda s: (-RANK[s.fit.verdict], s.entry.size_gb),
        default=None,
    )
    higher = max(
        (s for s in fitting if s.entry.quality > best.entry.quality),
        key=lambda s: (s.entry.quality, RANK[s.fit.verdict], -s.entry.size_gb),
        default=None,
    )
    return {
        "best": best.entry.id,
        "faster": faster.entry.id if faster else None,
        "higher_quality": higher.entry.id if higher else None,
    }


def headline(hardware: Hardware, scored: list[Scored]) -> dict[str, str]:
    gpu = hardware.best_gpu()
    capacity = gpu.vram_free_mb / 1024 if gpu else hardware.ram_free_gb
    tier = (
        "large"
        if capacity >= 14
        else "mid-size"
        if capacity >= 7
        else "small"
        if capacity >= 3
        else "very small"
    )
    if not any(s.fit.verdict != "wont_fit" for s in scored):
        return {
            "tier": "none",
            "text": "This machine does not have enough free memory for the listed models.",
        }
    if gpu:
        return {"tier": tier, "text": f"Your PC can run {tier} models on its GPU."}
    return {"tier": tier, "text": f"Your PC can run {tier} models on its CPU, which is slower."}
