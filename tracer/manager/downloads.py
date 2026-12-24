import asyncio
import contextlib
import time
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from tracer.manager.ollama import OllamaAdmin, OllamaError

TERMINAL = {"complete", "failed", "cancelled"}
SMOOTHING = 0.3
MIN_SAMPLE_S = 0.5


@dataclass
class Download:
    download_id: str
    name: str
    state: str = "queued"
    phase: str = "Starting"
    total_bytes: int = 0
    completed_bytes: int = 0
    speed_bps: float = 0.0
    error: str | None = None
    layers: dict[str, tuple[int, int]] = field(default_factory=dict)
    version: int = 0
    last_bytes: int = 0
    last_time: float = field(default_factory=time.monotonic)
    task: asyncio.Task[None] | None = None
    changed: asyncio.Event = field(default_factory=asyncio.Event)

    def snapshot(self) -> dict[str, Any]:
        percent = round(100 * self.completed_bytes / self.total_bytes, 1) if self.total_bytes else 0.0
        remaining = self.total_bytes - self.completed_bytes
        eta = round(remaining / self.speed_bps) if self.speed_bps > 1 and remaining > 0 else None
        return {
            "download_id": self.download_id,
            "name": self.name,
            "state": self.state,
            "phase": self.phase,
            "total_bytes": self.total_bytes,
            "completed_bytes": self.completed_bytes,
            "percent": percent,
            "speed_bps": round(self.speed_bps),
            "eta_s": eta,
            "error": self.error,
        }

    def publish(self) -> None:
        self.version += 1
        self.changed.set()

    def absorb(self, event: dict[str, Any]) -> None:
        status = str(event.get("status", ""))
        digest = event.get("digest")
        if digest and event.get("total"):
            self.layers[str(digest)] = (int(event["total"]), int(event.get("completed", 0)))
        self.total_bytes = sum(total for total, _ in self.layers.values())
        self.completed_bytes = sum(done for _, done in self.layers.values())
        self.state = "downloading"
        self.phase = "Downloading" if digest else status.capitalize()[:60]
        if status.startswith("verifying"):
            self.state, self.phase = "verifying", "Checking the files"
        now = time.monotonic()
        if now - self.last_time >= MIN_SAMPLE_S:
            rate = (self.completed_bytes - self.last_bytes) / (now - self.last_time)
            self.speed_bps = (
                rate if self.speed_bps == 0 else SMOOTHING * rate + (1 - SMOOTHING) * self.speed_bps
            )
            self.last_bytes, self.last_time = self.completed_bytes, now
        self.publish()


class DownloadManager:
    def __init__(self, ollama: OllamaAdmin) -> None:
        self.ollama = ollama
        self.jobs: dict[str, Download] = {}

    def active(self) -> Download | None:
        return next((job for job in self.jobs.values() if job.state not in TERMINAL), None)

    def start(self, name: str) -> Download:
        running = self.active()
        if running is not None:
            if running.name == name:
                return running
            raise RuntimeError(f"another download is running: {running.name}")
        job = Download(uuid4().hex[:12], name)
        self.jobs[job.download_id] = job
        job.task = asyncio.create_task(self.run(job))
        return job

    async def run(self, job: Download) -> None:
        try:
            async for event in self.ollama.pull(job.name):
                job.absorb(event)
            job.state, job.phase = "complete", "Ready"
            job.completed_bytes = job.total_bytes
        except OllamaError as error:
            job.state, job.phase, job.error = "failed", "Failed", str(error)
        except asyncio.CancelledError:
            job.state, job.phase = "cancelled", "Cancelled"
        except Exception:
            job.state, job.phase, job.error = "failed", "Failed", "The download stopped unexpectedly."
        job.publish()

    async def cancel(self, download_id: str) -> Download | None:
        job = self.jobs.get(download_id)
        if job is None:
            return None
        if job.task is not None and job.state not in TERMINAL:
            job.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await job.task
        return job

    def get(self, download_id: str) -> Download | None:
        return self.jobs.get(download_id)

    def listing(self) -> list[dict[str, Any]]:
        recent = sorted(self.jobs.values(), key=lambda job: job.last_time, reverse=True)[:5]
        return [job.snapshot() for job in recent]
