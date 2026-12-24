import argparse
import json
import os
import time
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
PROFILES: dict[str, dict[str, Any]] = {
    "qwen3-8b": {
        "name": "qwen3:8b-q4_K_M",
        "digest": "sha256:b3d9ba7c899cfd112df2574c6a91458a70b724c5e4e50dfffd75574b2d1648e7",
        "aliases": ["sha256:500a1f067a9f782620b40bee6f7b0c89e17ae61f686b92c24933e4ca4b2b8b41"],
        "min_memory_gb": 7,
    },
    "qwen3-4b": {
        "name": "qwen3:4b-q4_K_M",
        "digest": "sha256:2506fc962873ce25ee9aa95c6d69babe97f1a0d308ef48cba743182ca8356ce9",
        "aliases": ["sha256:2bfd38a7daaf4b1037efe517ccb73d1a3bbd4822cf89f1a82be1569050a114e0"],
        "min_memory_gb": 4,
    },
}
ORDER = ("qwen3-8b", "qwen3-4b")
HEAVIEST_ROLE: dict[str, Any] = {
    "role": "diagnostician",
    "input_tokens": 4400,
    "output_tokens": 700,
    "wait_s": 240,
}
MARGIN = 0.6
FILLER = " ".join(
    f"row {i} loaded {i * 7 % 13} records into stage table at minute {i % 60}." for i in range(70)
)


def measure(url: str, name: str, timeout: float = 300) -> dict[str, Any]:
    body = {
        "model": name,
        "stream": False,
        "think": False,
        "prompt": f"Run {time.time_ns()}. {FILLER}\nSummarise the rows above in about eighty words.",
        "options": {"seed": 42, "temperature": 0.2, "num_ctx": 8192, "num_predict": 96},
    }
    started = time.monotonic()
    response = httpx.post(f"{url}/api/generate", json=body, timeout=timeout)
    response.raise_for_status()
    data = response.json()
    prompt_rate = data["prompt_eval_count"] / max(data["prompt_eval_duration"] / 1e9, 1e-3)
    output_rate = data["eval_count"] / max(data["eval_duration"] / 1e9, 1e-3)
    estimate = (
        HEAVIEST_ROLE["input_tokens"] / prompt_rate
        + HEAVIEST_ROLE["output_tokens"] / output_rate
        + data.get("load_duration", 0) / 1e9
    )
    return {
        "prompt_tokens_per_s": round(prompt_rate, 1),
        "output_tokens_per_s": round(output_rate, 1),
        "load_s": round(data.get("load_duration", 0) / 1e9, 1),
        "wall_s": round(time.monotonic() - started, 1),
        "estimated_heaviest_role_s": round(estimate, 1),
        "fits": estimate <= HEAVIEST_ROLE["wait_s"] * MARGIN,
    }


def pinned(spec: dict[str, Any], digest: str | None) -> bool:
    return digest is not None and (digest == spec["digest"] or digest in spec.get("aliases", []))


def installed(url: str) -> dict[str, str]:
    response = httpx.get(f"{url}/api/tags", timeout=10)
    response.raise_for_status()
    return {
        m["name"]: "sha256:" + str(m.get("digest", "")).removeprefix("sha256:")
        for m in response.json()["models"]
    }


def memory_gb() -> float | None:
    try:
        lines = Path("/proc/meminfo").read_text().splitlines()
    except OSError:
        return None
    values = {line.split(":")[0]: line.split()[1] for line in lines if ":" in line}
    return int(values["MemAvailable"]) / 1048576 if "MemAvailable" in values else None


def loaded_gb(url: str) -> float:
    try:
        response = httpx.get(f"{url}/api/ps", timeout=10)
        response.raise_for_status()
    except httpx.HTTPError:
        return 0.0
    return sum(m.get("size", 0) for m in response.json().get("models", [])) / 1073741824


def choose(url: str, prefer: str = "qwen3-8b") -> dict[str, Any]:
    models = installed(url)
    free = memory_gb()
    memory = None if free is None else free + loaded_gb(url)
    tried: list[dict[str, Any]] = []
    order = [prefer] + [p for p in ORDER if p != prefer]
    for profile in order:
        spec = PROFILES[profile]
        entry: dict[str, Any] = {"profile": profile, "name": spec["name"]}
        tried.append(entry)
        if not pinned(spec, models.get(spec["name"])):
            entry["skipped"] = (
                "not installed"
                if spec["name"] not in models
                else f"digest {models[spec['name']]} is not the pinned one"
            )
            continue
        if memory is not None and memory < spec["min_memory_gb"]:
            entry["skipped"] = f"{memory:.1f} GB memory available, {spec['min_memory_gb']} GB needed"
            continue
        try:
            entry.update(measure(url, spec["name"]))
        except (httpx.HTTPError, KeyError) as error:
            entry["skipped"] = f"measurement failed: {str(error)[:160]}"
            continue
        entry["reported_digest"] = models[spec["name"]]
        if entry["fits"]:
            return record(profile, "fits the heaviest role's wait with margin", tried, memory)
    usable = [t for t in tried if "skipped" not in t]
    if usable:
        fastest = min(usable, key=lambda t: t["estimated_heaviest_role_s"])
        return record(
            fastest["profile"],
            "no profile fits the heaviest role's wait on this hardware; the fastest is used and slow roles may time out",
            tried,
            memory,
            degraded=True,
        )
    return {
        "profile": None,
        "reason": "no pinned model is installed and usable",
        "tried": tried,
        "memory_gb": memory,
    }


def record(
    profile: str, reason: str, tried: list[dict[str, Any]], memory: float | None, degraded: bool = False
) -> dict[str, Any]:
    spec = PROFILES[profile]
    reported = next(t.get("reported_digest") for t in tried if t["profile"] == profile)
    return {
        "profile": profile,
        "name": spec["name"],
        "digest": reported,
        "pinned_manifest_digest": spec["digest"],
        "reason": reason,
        "degraded": degraded,
        "heaviest_role": HEAVIEST_ROLE,
        "tried": tried,
        "memory_gb": None if memory is None else round(memory, 1),
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Measure local model capacity and choose the 8B or 4B profile"
    )
    parser.add_argument("--url", default=os.environ.get("TRACER_MODEL__URL", "http://127.0.0.1:11434"))
    parser.add_argument("--prefer", choices=ORDER, default="qwen3-8b")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = choose(args.url, args.prefer)
    text = json.dumps(result, indent=1)
    if args.output:
        args.output.write_text(text)
    print(text)
    raise SystemExit(0 if result["profile"] else 3)


if __name__ == "__main__":
    main()
