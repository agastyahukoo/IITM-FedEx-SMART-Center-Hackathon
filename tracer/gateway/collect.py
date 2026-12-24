import hashlib
import json
import os
import re
import shutil
from pathlib import Path
from typing import Any

from tracer.common.settings import LiveConfig
from tracer.common.timeutil import iso, utcnow
from tracer.ingest.convert import IngestError, convert

ALERT_FIELDS = (
    "source_event_id",
    "fired_at",
    "rule",
    "threshold",
    "reporting_interval",
    "resource",
    "message",
    "metric",
    "comparator",
    "percentile",
    "status_class",
    "window",
    "batch",
    "partition",
    "logical_date",
)


PROJECT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-]{0,99}")


class CollectionError(Exception):
    pass


def digest_of(path: Path) -> str:
    sha = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            sha.update(block)
    return sha.hexdigest()


def stage(root: Path, staging: Path, config: LiveConfig) -> list[dict[str, Any]]:
    copied: list[dict[str, Any]] = []
    total = 0
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if path.is_symlink() or not path.is_file() or any(p.startswith(".") for p in relative.parts):
            continue
        size = path.stat().st_size
        total += size
        if len(copied) >= config.max_files or total > config.max_bytes:
            raise CollectionError(
                f"the live source holds more than {config.max_files} files or {config.max_bytes} bytes"
            )
        target = staging / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
        copied.append({"path": str(relative), "bytes": size, "sha256": digest_of(target)})
    return copied


def source_for(config: LiveConfig, project: str) -> Path | None:
    if project in config.sources:
        return config.sources[project] if config.sources[project].is_dir() else None
    if config.root is None or not PROJECT.fullmatch(project):
        return None
    folder = config.root / project
    return folder if folder.is_dir() and not folder.is_symlink() else None


def received_alert(run_id: str, scope: dict[str, Any]) -> dict[str, Any]:
    alert = {k: v for k, v in (scope.get("alert") or {}).items() if k in ALERT_FIELDS and v is not None}
    if not alert.get("fired_at") or not alert.get("resource"):
        raise CollectionError("the received alert has no time or resource")

    event = str(alert.get("source_event_id") or run_id)
    name = f"live-{hashlib.sha256(event.encode()).hexdigest()[:12]}"
    return {"alert_id": name, "environment": scope.get("environment"), **alert}


def projects(config: LiveConfig) -> list[str]:
    found = {name for name, path in config.sources.items() if path.is_dir()}
    if config.root is not None and config.root.is_dir():
        found |= {
            p.name
            for p in config.root.iterdir()
            if p.is_dir() and not p.is_symlink() and PROJECT.fullmatch(p.name)
        }
    return sorted(found)


def related_alerts(scope: dict[str, Any]) -> list[dict[str, Any]]:
    keep = (*ALERT_FIELDS, "alert_id")
    return [{k: v for k, v in a.items() if k in keep and v is not None} for a in scope.get("related") or []]


def environment_of(building: Path, manifest: dict[str, Any], scope: dict[str, Any]) -> str:
    for named in (scope.get("environment"), manifest.get("environment")):
        if named not in (None, "", "unknown"):
            return str(named)
    runs = building / "pipeline_runs.json"
    rows = json.loads(runs.read_text()).get("runs", []) if runs.is_file() else []
    names = {str(r["environment"]) for r in rows if isinstance(r, dict) and r.get("environment")}
    return names.pop() if len(names) == 1 else "unknown"


def freeze(folder: Path) -> None:
    for path in folder.rglob("*"):
        if path.is_file():
            path.chmod(0o444)


def collect(config: LiveConfig, run_id: str, scope: dict[str, Any]) -> Path:
    project = str(scope.get("project") or "")
    target = config.snapshots / run_id
    if (target / "collection.json").is_file():
        return target
    root = source_for(config, project)
    if root is None:
        raise CollectionError(f"no live source is configured for project {project or 'unknown'}")
    alert = received_alert(run_id, scope)
    staging = config.snapshots / f".staging-{run_id}"
    building = config.snapshots / f".building-{run_id}"
    for folder in (staging, building):
        shutil.rmtree(folder, ignore_errors=True)
    staging.mkdir(parents=True)
    try:
        files = stage(root, staging, config)
        if not files:
            raise CollectionError(f"the live source for project {project} holds no files")
        try:
            manifest = convert(staging, building, alert=alert, related=related_alerts(scope))
        except IngestError as error:
            raise CollectionError(f"the live source could not be read: {error}") from error
        manifest |= {
            "primary_alert": alert["alert_id"],
            "data_cutoff": alert["fired_at"],
            "environment": environment_of(building, manifest, scope),
            "project": project,
        }
        (building / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n")
        listing = json.dumps(files, sort_keys=True).encode()
        record = {
            "run_id": run_id,
            "project": project,
            "collected_at": iso(utcnow()),
            "files": files,
            "digest": hashlib.sha256(listing).hexdigest(),
        }
        (building / "collection.json").write_text(json.dumps(record, indent=1) + "\n")
        freeze(building)
        shutil.rmtree(target, ignore_errors=True)
        os.replace(building, target)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        shutil.rmtree(building, ignore_errors=True)
    return target


def collection_of(folder: Path) -> dict[str, Any]:
    record: dict[str, Any] = json.loads((folder / "collection.json").read_text())
    return {
        "mode": "live_collection",
        "snapshot": folder.name,
        "collected_at": record["collected_at"],
        "files": len(record["files"]),
        "digest": record["digest"],
    }
