import argparse
import asyncio
import json
import shutil
import time
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from eval.capacity import loaded_gb
from tracer.common.settings import ModelConfig, get_settings
from tracer.model.client import ModelClient, ModelDigestMismatch, ModelUnavailable, OllamaClient

MIN_FREE_DISK_GB = 2.0
MIN_FREE_MEMORY_GB = 6.0


class ModelRequestFailed(Exception):
    pass


class Ping(BaseModel):
    ok: bool


def add_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--model",
        choices=["rules", "local"],
        default="rules",
        help="rules: deterministic analysis only; local: the configured local model, verified before use",
    )
    parser.add_argument(
        "--allow-fallback",
        action="store_true",
        help="with --model local, export rules-only packages marked as a failed model request instead of stopping",
    )


def free_memory_gb() -> float | None:
    try:
        lines = Path("/proc/meminfo").read_text().splitlines()
    except OSError:
        return None
    values = {line.split(":")[0]: line.split()[1] for line in lines if ":" in line}
    return int(values["MemAvailable"]) / 1048576 if "MemAvailable" in values else None


async def preflight(client: OllamaClient, config: ModelConfig) -> dict[str, Any]:
    info = await client.verify()
    checks: dict[str, Any] = {
        "name": info.name,
        "digest": info.digest,
        "server_version": info.server_version,
        "configured": {
            "seed": config.seed,
            "temperature": config.temperature,
            "num_ctx": config.num_ctx,
            "thinking": config.thinking,
        },
        "free_disk_gb": round(shutil.disk_usage(Path.cwd()).free / 1e9, 1),
        "free_memory_gb": None
        if (memory := free_memory_gb()) is None
        else round(memory + loaded_gb(config.url), 1),
    }
    started = time.monotonic()
    result = await client.complete(
        "Answer with JSON only.", 'Return {"ok": true}.', Ping.model_json_schema(), 32, 120
    )
    checks["warm_up_s"] = round(time.monotonic() - started, 1)
    checks["structured_output"] = valid_ping(result.text)
    checks["effective"] = dict(client.accepted)
    checks["token_counts"] = "reported" if result.input_tokens is not None else "not reported"
    problems = [
        p
        for p, failed in (
            ("structured JSON output failed", not checks["structured_output"]),
            ("free disk below 2 GB", checks["free_disk_gb"] < MIN_FREE_DISK_GB),
            (
                "free memory below 6 GB, counting the memory of models already loaded",
                checks["free_memory_gb"] is not None and checks["free_memory_gb"] < MIN_FREE_MEMORY_GB,
            ),
        )
        if failed
    ]
    checks["problems"] = problems
    if problems:
        raise ModelRequestFailed("; ".join(problems))
    return checks


def valid_ping(text: str) -> bool:
    try:
        return Ping.model_validate_json(text).ok
    except ValueError:
        return False


async def model_for(mode: str, allow_fallback: bool = False) -> tuple[ModelClient | None, dict[str, Any]]:
    if mode == "rules":
        return None, {"mode": "rules_only", "verification": "not requested"}
    config = get_settings().model
    client = OllamaClient(config)
    try:
        checks = await preflight(client, config)
    except (ModelUnavailable, ModelDigestMismatch, ModelRequestFailed) as error:
        record = {"mode": "model_requested", "verification": "FAILED", "reason": str(error)[:300]}
        if not allow_fallback:
            raise ModelRequestFailed(json.dumps(record)) from error
        return None, record | {"fallback": "rules-only packages, each marked rules_only"}
    finally:
        await client.client.aclose()
    return OllamaClient(config), {"mode": "model", "verification": "passed", **checks}


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify the configured local model before a model run")
    parser.parse_args()
    try:
        _, record = asyncio.run(model_for("local"))
    except ModelRequestFailed as error:
        print(f"MODEL VERIFICATION FAILED: {error}")
        raise SystemExit(3) from error
    print(json.dumps(record, indent=1))


if __name__ == "__main__":
    main()
