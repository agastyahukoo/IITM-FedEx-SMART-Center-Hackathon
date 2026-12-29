import hashlib
import json
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any

from tracer.common.settings import LiveConfig
from tracer.common.timeutil import iso, parse_ts, utcnow
from tracer.gateway.adapters.bundle import PROVENANCE
from tracer.gateway.connectors.gather import Connectors, Gathered, attach, place_rows
from tracer.gateway.connectors.registry import RegistryError
from tracer.gateway.scope import SourceScope, scope_name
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


PARTIAL = (".staging-", ".building-")
LEFTOVER_S = 3600.0
SHARE_FROM_BYTES = 4096
SNAPSHOTS_COMPARED = 50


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
        copied.append({"path": str(relative), "bytes": size, "sha256": copy_of(path, target, config)})
    return copied


def copy_of(source: Path, target: Path, config: LiveConfig) -> str:
    sha, written = hashlib.sha256(), 0
    with source.open("rb") as reading, target.open("xb") as writing:
        while block := reading.read(1 << 20):
            written += len(block)
            if written > config.max_bytes:
                raise CollectionError(f"the live source holds more than {config.max_bytes} bytes")
            sha.update(block)
            writing.write(block)
    return sha.hexdigest()


def contents_of(folder: Path) -> dict[str, str]:
    return {
        path.relative_to(folder).as_posix(): digest_of(path)
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def earlier_snapshot(config: LiveConfig, project: str, environment: str) -> Path | None:
    if not config.snapshots.is_dir():
        return None
    records = [
        (record.stat().st_mtime, path)
        for path in config.snapshots.iterdir()
        if not path.name.startswith(".")
        and not path.is_symlink()
        and (record := path / "collection.json").is_file()
    ]
    for _, path in sorted(records, reverse=True)[:SNAPSHOTS_COMPARED]:
        try:
            told = json.loads((path / "collection.json").read_text())
        except (OSError, ValueError):
            continue
        if told.get("project") == project and told.get("environment") == environment:
            return path
    return None


def share_unchanged(building: Path, contents: dict[str, str], earlier: Path | None) -> int:
    if earlier is None:
        return 0
    try:
        known = json.loads((earlier / "collection.json").read_text()).get("contents") or {}
    except (OSError, ValueError):
        return 0
    shared = 0
    for name, digest in contents.items():
        held, mine = earlier / name, building / name
        if known.get(name) != digest or held.is_symlink() or mine.stat().st_size < SHARE_FROM_BYTES:
            continue
        linked = mine.with_name(f".{mine.name}.link")
        try:
            if digest_of(held) != digest:
                continue
            os.link(held, linked)
            os.replace(linked, mine)
        except OSError:
            linked.unlink(missing_ok=True)
            continue
        shared += 1
    return shared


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


def environment_of(building: Path, configured: str | None) -> str:
    if configured:
        return configured
    runs = building / "pipeline_runs.json"
    rows = json.loads(runs.read_text()).get("runs", []) if runs.is_file() else []
    names = {str(r["environment"]) for r in rows if isinstance(r, dict) and r.get("environment")}
    return names.pop() if len(names) == 1 else "unknown"


def freeze(folder: Path) -> None:
    folder.chmod(0o700)
    for path in folder.rglob("*"):
        path.chmod(0o400 if path.is_file() else 0o700)


def clear_leftovers(config: LiveConfig, older_than_s: float) -> list[str]:
    if not config.snapshots.is_dir():
        return []
    limit = time.time() - older_than_s
    cleared = []
    for path in sorted(config.snapshots.iterdir()):
        if path.name.startswith(PARTIAL) and not path.is_symlink() and path.stat().st_mtime < limit:
            shutil.rmtree(path, ignore_errors=True)
            cleared.append(path.name)
    return cleared


def gathered(
    connectors: Connectors | None,
    project: str,
    alert: dict[str, Any],
    configured: str | None,
    aliases: dict[str, dict[str, str]] | None,
) -> tuple[Gathered | None, str | None]:
    if connectors is None or project.casefold() not in {p.casefold() for p in connectors.projects}:
        return None, configured
    told = scope_name(alert.get("environment"), (aliases or {}).get("environment", {}))
    try:
        sources = connectors.serving(project, told or configured)
    except RegistryError as error:
        raise CollectionError(str(error)) from error
    if not sources:
        return None, configured
    environment = sources[0].environment
    if configured and configured.casefold() != environment.casefold():
        raise CollectionError("the project folder and its connected sources cover different environments")
    return connectors.gather(sources, parse_ts(alert["fired_at"])), environment


def collect(
    config: LiveConfig,
    run_id: str,
    scope: dict[str, Any],
    aliases: dict[str, dict[str, str]] | None = None,
    connectors: Connectors | None = None,
) -> Path:
    project = str(scope.get("project") or "")
    target = config.snapshots / run_id
    if (target / "collection.json").is_file():
        return target
    root = source_for(config, project)
    alert = received_alert(run_id, scope)
    found, configured = gathered(connectors, project, alert, config.source_environments.get(project), aliases)
    if root is None and found is None:
        raise CollectionError(f"no live source is configured for project {project or 'unknown'}")
    staging = config.snapshots / f".staging-{run_id}"
    building = config.snapshots / f".building-{run_id}"
    for folder in (staging, building):
        shutil.rmtree(folder, ignore_errors=True)
    staging.mkdir(parents=True, mode=0o700)
    try:
        files = stage(root, staging, config) if root is not None else []
        if not files and found is None:
            raise CollectionError(f"the live source for project {project} holds no files")
        if found is not None:
            place_rows(staging, found)
        try:
            manifest = convert(staging, building, alert=alert, related=related_alerts(scope))
        except IngestError as error:
            raise CollectionError(f"the live source could not be read: {error}") from error
        source_manifest = staging / "manifest.json"
        mounted = json.loads(source_manifest.read_text()) if source_manifest.is_file() else {}
        source_scope = SourceScope.bind({"project": project, "environment": configured}, aliases or {})
        declared_scope = SourceScope.bind(mounted, aliases or {})
        if declared_scope.project and declared_scope.project != source_scope.project:
            raise CollectionError("the mounted source declares a different project")
        if (
            source_scope.environment
            and declared_scope.environment
            and source_scope.environment != declared_scope.environment
        ):
            raise CollectionError("the mounted source declares a different environment")
        environment = environment_of(building, configured or declared_scope.environment)
        alerts_path = building / "alerts.json"
        alerts = json.loads(alerts_path.read_text())
        environment_aliases = (aliases or {}).get("environment", {})
        for row in alerts["alerts"]:
            if row.get("alert_id") != alert["alert_id"]:
                continue
            row["project"] = project
            requested = scope_name(row.get("environment"), environment_aliases)
            if environment == "unknown":
                row.pop("environment", None)
            elif requested is None:
                row["environment"] = environment
        alerts_path.write_text(json.dumps(alerts, indent=1) + "\n", newline="\n")
        manifest |= {
            "primary_alert": alert["alert_id"],
            "data_cutoff": alert["fired_at"],
            "environment": environment,
            "project": project,
        }
        (building / PROVENANCE).unlink(missing_ok=True)
        served = attach(building, found) if found is not None else None
        if found is not None:
            manifest["import_notes"] = [*(manifest.get("import_notes") or []), *found.notes]
        (building / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n", newline="\n")
        contents = contents_of(building)
        shared = share_unchanged(building, contents, earlier_snapshot(config, project, environment))
        listing = json.dumps(files, sort_keys=True).encode()
        record = {
            "run_id": run_id,
            "project": project,
            "environment": environment,
            "collected_at": iso(utcnow()),
            "files": files,
            "digest": hashlib.sha256(listing + (served or "").encode()).hexdigest(),
            "sources": found.sources if found is not None else [],
            "contents": contents,
            "shared_files": shared,
        }
        (building / "collection.json").write_text(json.dumps(record, indent=1) + "\n", newline="\n")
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
        "sources": record.get("sources", []),
    }
