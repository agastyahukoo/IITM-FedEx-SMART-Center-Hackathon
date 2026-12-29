import json
import re
import threading
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tracer.common.timeutil import original_offset, parse_ts
from tracer.domain.base import SourceOutcome
from tracer.gateway.adapters.base import AdapterResult, Discovery, RawRecord, ReadQuery
from tracer.gateway.adapters.rows import BrokenLayout, RowIndex, field_of, index_rows
from tracer.gateway.adapters.tidy import Shapes, tidy
from tracer.gateway.sanitise.collapse import collapse
from tracer.gateway.scope import SCOPE_FIELDS, SourceScope

BLOCKED_NAME = re.compile(
    r"(?i)answer|solution|ground[\s_-]?truth"
    r"|(?:^|[/\\])(?:expected|keys?)(?:\.\w+)*(?:$|[/\\])"
    r"|(?:scoring|marking|grading)[\s_-]?key"
    r"|expected[\s_-]*(?:root|cause|diagnos|finding|verdict|result|output|package|report|class|mechanism)"
)
ARCHIVE_SUFFIXES = {".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar"}
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_COLLECTED_BYTES = 128 * 1024 * 1024
MAX_EACH = 10
SUPPORTED_SCHEMAS = ("tracer-bundle/1",)
PROVENANCE = "sources.json"
MEMBERS = 50
POOR = {
    "denied": SourceOutcome.denied,
    "timeout": SourceOutcome.timeout,
    "unavailable": SourceOutcome.unavailable,
    "partial": SourceOutcome.partial,
    "pagination_incomplete": SourceOutcome.pagination_incomplete,
}
PARTLY = {SourceOutcome.partial, SourceOutcome.pagination_incomplete}


KINDS_OF_WORK = ("pipeline", "task")
KINDS = {
    "table": ("view", "materialized view", "file", "object", "bucket", "topic", "stream", "dataset", "feed"),
    "task": ("job", "operator", "step", "transform"),
    "pipeline": ("dag", "workflow", "flow"),
    "dashboard": ("report", "chart"),
    "extract": ("export", "sync"),
    "service": ("api", "endpoint", "application", "microservice"),
}


def asset_kind(word: str) -> str:
    plain = " ".join(word.lower().replace("_", " ").replace("-", " ").split())
    return next((kind for kind, words in KINDS.items() if plain == kind or plain in words), word)


class BundleError(Exception):
    pass


@dataclass(frozen=True)
class Mapping:
    schema: str
    sources: list[dict[str, Any]]
    repo: dict[str, Any]
    shapes: Shapes = field(default_factory=dict)


def load_mappings(directory: Path) -> dict[str, Mapping]:
    if not directory.is_dir():
        raise FileNotFoundError(
            f"source mappings not found at {directory.resolve()}: run from the project folder"
            " or set TRACER_BUNDLES__MAPPINGS_DIR"
        )
    loaded: dict[str, Mapping] = {}
    for path in sorted(directory.glob("*.toml")):
        data = tomllib.loads(path.read_text())
        loaded[data["schema"]] = Mapping(
            data["schema"], data.get("sources", []), data.get("repo", {}), data.get("shapes", {})
        )
    return loaded


get_path = field_of


def safe_file(root: Path, relative: str, max_bytes: int = MAX_FILE_BYTES) -> Path:
    if BLOCKED_NAME.search(relative) or Path(relative).suffix.lower() in ARCHIVE_SUFFIXES:
        raise BundleError(f"rejected file name {relative!r}")
    candidate = root / relative
    current = root
    for part in Path(relative).parts:
        current = current / part
        if current.is_symlink():
            raise BundleError(f"symlink rejected in {relative!r}")
    resolved = candidate.resolve()
    if root.resolve() not in resolved.parents and resolved != root.resolve():
        raise BundleError(f"path escapes bundle: {relative!r}")
    if not resolved.is_file():
        raise FileNotFoundError(relative)
    if resolved.stat().st_size > max_bytes:
        raise BundleError(f"file too large: {relative!r}")
    return resolved


def read_text_strict(path: Path) -> str:
    try:
        return path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as error:
        raise BundleError(f"unsupported encoding in {path.name}") from error


@dataclass(frozen=True)
class Provenance:
    files: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)
    repo: dict[str, dict[str, Any]] = field(default_factory=dict)
    capabilities: dict[str, dict[str, str]] = field(default_factory=dict)

    @classmethod
    def load(cls, root: Path) -> "Provenance":
        try:
            data = json.loads(read_text_strict(safe_file(root, PROVENANCE, MAX_COLLECTED_BYTES)))
            return cls(data["files"], data["repo"], data["capabilities"])
        except FileNotFoundError:
            return cls()
        except (KeyError, TypeError, ValueError) as error:
            raise BundleError(f"unreadable record of the connected sources: {error}") from error

    def place(self, file: str, index: int) -> dict[str, Any] | None:
        return self.files.get(file, {}).get(str(index))

    def judge(self, capability: str, result: AdapterResult) -> AdapterResult:
        served = self.capabilities.get(capability, {})
        poor = {name: POOR[said] for name, said in sorted(served.items()) if said in POOR}
        result.notes.extend(
            f"{name}: {'read only in part' if said in PARTLY else f'not read, {said.value}'}"
            for name, said in poor.items()
        )
        if not poor:
            if served and result.outcome is SourceOutcome.unsupported:
                result.outcome = SourceOutcome.empty
        elif result.records:
            if result.outcome is SourceOutcome.ok:
                result.outcome = SourceOutcome.partial
        elif result.outcome in {SourceOutcome.empty, SourceOutcome.unsupported}:
            result.outcome = next((s for s in poor.values() if s not in PARTLY), SourceOutcome.partial)
        return result


class BundleAdapter:
    def __init__(
        self,
        root: Path,
        mappings: dict[str, Mapping],
        max_record_bytes: int = 65536,
        aliases: dict[str, dict[str, str]] | None = None,
        collected: bool = False,
    ) -> None:
        self.root = root
        self.provenance = Provenance.load(root) if collected else Provenance()
        self.max_file_bytes = MAX_COLLECTED_BYTES if collected else MAX_FILE_BYTES
        self.indexes: dict[str, RowIndex] = {}
        self.indexing = threading.Lock()
        self.mappings = mappings
        self.max_record_bytes = max_record_bytes
        self.notes: list[str] = []
        self.manifest = self.load_manifest()
        self.aliases = aliases or {}
        self.scope = SourceScope.bind(self.manifest, self.aliases)
        self.mapping = self.mappings.get(self.manifest.get("schema", ""))
        self.catalog_types: dict[str, str] | None = None
        self.workload_types: dict[str, str] | None = None

    def load_manifest(self) -> dict[str, Any]:
        try:
            data = json.loads(read_text_strict(safe_file(self.root, "manifest.json")))
        except (FileNotFoundError, BundleError, json.JSONDecodeError) as error:
            raise BundleError(f"unreadable bundle manifest: {error}") from error
        if not isinstance(data, dict):
            raise BundleError("bundle manifest is not an object")
        return data

    def read(self, query: ReadQuery) -> AdapterResult:
        return self.provenance.judge(query.capability, self.read_files(query))

    def read_files(self, query: ReadQuery) -> AdapterResult:
        if self.mapping is None:
            return AdapterResult(
                SourceOutcome.unsupported,
                notes=[f"no source mapping for bundle schema {self.manifest.get('schema')!r}"],
            )
        if query.capability in self.mapping.repo.get("capabilities", []):
            return self.read_repo(query)
        sources = [
            s
            for s in self.mapping.sources
            if query.capability in s["capabilities"]
            and not (s.get("optional") and not (self.root / s["file"]).is_file())
        ]
        if not sources:
            return AdapterResult(
                SourceOutcome.unsupported, notes=[f"no source type maps to {query.capability}"]
            )
        merged = AdapterResult(SourceOutcome.empty)
        if query.capability == "alert.get":
            merged.notes.extend(
                f"import: {n}" for n in self.manifest.get("import_notes", []) if isinstance(n, str)
            )
        missing: list[str] = []
        for source in sources:
            result = self.read_source(source, query)
            if result.outcome is SourceOutcome.unsupported:
                missing.append(source["file"])
            merged.notes.extend(result.notes)
            merged.records.extend(result.records)
            merged.bytes_read += result.bytes_read
            merged.truncated = merged.truncated or result.truncated
            if result.next_offset is not None:
                merged.next_offset = result.next_offset
        if missing and not merged.records and len(missing) == len(sources):
            merged.outcome = SourceOutcome.unsupported
            merged.notes.append(f"bundle has no file for {', '.join(missing)}")
        elif merged.records:
            merged.records.sort(key=lambda r: (r.event_time is None, r.event_time, r.locator.get("index", 0)))
            merged.outcome = (
                SourceOutcome.partial
                if any("rejected" in n or n.startswith("scope excluded ") for n in merged.notes)
                else SourceOutcome.ok
            )
            if merged.truncated:
                merged.outcome = SourceOutcome.pagination_incomplete
        elif any("rejected" in n or "unreadable" in n for n in merged.notes):
            merged.outcome = SourceOutcome.unavailable
        return merged

    def index_of(self, source: dict[str, Any]) -> RowIndex:
        with self.indexing:
            if source["name"] not in self.indexes:
                path = safe_file(self.root, source["file"], self.max_file_bytes)
                try:
                    self.indexes[source["name"]] = index_rows(
                        path,
                        read_text_strict(path),
                        source.get("records"),
                        source.get("format") == "jsonl",
                        {*source["match"], *(KINDS_OF_WORK if source["source_type"] == "task_run" else ())},
                        lambda rows: self.scope.mixed_dimensions(rows, self.aliases),
                    )
                except BrokenLayout as error:
                    raise BundleError(f"{source['file']}: {error}") from error
            return self.indexes[source["name"]]

    def chosen(self, source: dict[str, Any], index: RowIndex, names: set[Any], query: ReadQuery) -> list[int]:
        wanted = source["match"]
        if query.identity.get("type") == "alert_scope":
            every = source["name"] == "alerts" or not wanted or source.get("whole_platform")
            return list(range(index.count)) if every else []
        return index.named(wanted, names)

    def read_source(self, source: dict[str, Any], query: ReadQuery) -> AdapterResult:
        try:
            index = self.index_of(source)
        except FileNotFoundError:
            return AdapterResult(
                SourceOutcome.unsupported, notes=[f"{source['file']} is not present in the bundle"]
            )
        except (BundleError, json.JSONDecodeError) as error:
            return AdapterResult(SourceOutcome.unavailable, notes=[f"{source['file']} unreadable: {error}"])
        notes: list[str] = []
        records: list[RawRecord] = []
        names = {query.identity.get("name")} if query.identity.get("name") else set()
        one_run = query.capability == "runs.get" and query.identity.get("type") != "alert_scope"
        run_id = query.parameters.get("run_id") if one_run else None
        chosen = self.chosen(source, index, names, query)
        excluded: dict[str, int] = {}
        for number, row in index.rows(sorted({*chosen, *index.broken})):
            if not isinstance(row, dict):
                notes.append(f"{source['file']} record {number} rejected: not an object")
                continue
            if run_id is not None and row.get("run_id") != run_id:
                continue
            if reason := self.scope.exclusion(row, self.aliases, index.mixed):
                excluded[reason] = excluded.get(reason, 0) + 1
                continue
            if len(json.dumps(row)) > self.max_record_bytes:
                notes.append(f"{source['file']} record {number} rejected: oversized")
                continue
            if source["source_type"] == "alert" and isinstance(row.get("resource"), str):
                row = {**row, "resource": {"name": row["resource"], "type": "unknown"}}
            elif source["source_type"] == "alert" and not isinstance(row.get("resource"), dict | None):
                row = {k: v for k, v in row.items() if k != "resource"}
                notes.append(
                    f"{source['file']} record {number}: its resource is not readable and was left out"
                )
            tidied, said = tidy(
                source, row, self.mapping.shapes if self.mapping else {}, f"{source['file']} record {number}"
            )
            notes += said
            if tidied is None:
                continue
            record = self.to_raw(source, tidied, number, query, notes)
            if record is not None:
                records.append(record)
        notes.extend(
            f"scope excluded {count} record(s): {reason}" for reason, count in sorted(excluded.items())
        )
        held = self.in_force(source, records, query)
        records = [*held, *self.filter_window(records, query)]
        records.sort(key=lambda r: (r.event_time is None, r.event_time, r.locator["index"]))
        if source.get("collapse"):
            records = self.collapse_records(source, records)
        start = query.offset
        page = records[start : start + query.limit]
        truncated = start + query.limit < len(records)
        if not records:
            notes.append(f"{source['file']}: no records match the handle and window")
        return AdapterResult(
            SourceOutcome.ok if page else SourceOutcome.empty,
            records=page,
            notes=notes,
            truncated=truncated,
            next_offset=start + query.limit if truncated else None,
            bytes_read=sum(len(json.dumps(r.fields)) for r in page),
        )

    def to_raw(
        self, source: dict[str, Any], row: dict[str, Any], index: int, query: ReadQuery, notes: list[str]
    ) -> RawRecord | None:
        event_raw = get_path(row, source["event_time"]) if "event_time" in source else None
        observed_raw = get_path(row, source["observed_time"]) if "observed_time" in source else event_raw
        try:
            event_time = parse_ts(event_raw) if event_raw else None
            observed = parse_ts(observed_raw) if observed_raw else event_time
        except ValueError:
            notes.append(f"{source['file']} record {index} rejected: unparseable timestamp")
            return None
        if observed is not None and observed > query.cutoff:
            return None
        origin = row.get(source["origin_key_field"]) if source.get("origin_key_field") else None
        try:
            origin_key = origin or render_template(source["origin_key"], row)
        except KeyError:
            origin_key = f"{source['name']}:{index}"
        scoped = {
            key: getattr(self.scope, key) for key in SCOPE_FIELDS if getattr(self.scope, key) is not None
        }
        values = {
            key: value
            for key, value in scoped.items()
            if key in row or source["source_type"] in {"alert", "task_run", "warehouse_job", "past_incident"}
        }
        place = self.provenance.place(source["file"], index)
        return RawRecord(
            source_type=source["source_type"],
            locator={
                "file": source["file"],
                "index": index,
                "scope": scoped,
                "inherited_scope": sorted(key for key in scoped if row.get(key) is None),
                **({"source": place} if place else {}),
            },
            locator_key=same_record(place, str(origin_key)) if place else None,
            fields=row | values,
            allow=list(dict.fromkeys([*source["allow"], *values])),
            text_fields=source.get("text_fields", []),
            origin_key=str(origin_key),
            event_time=event_time,
            observation_time=observed,
            original_offset=original_offset(str(event_raw)) if event_raw else None,
            revision=str(get_path(row, source["revision"]))
            if source.get("revision") and get_path(row, source["revision"])
            else None,
            units=source.get("units", {}),
            discovered=self.discoveries(source, row),
            injection_profile="text",
        )

    @staticmethod
    def in_force(source: dict[str, Any], records: list[RawRecord], query: ReadQuery) -> list[RawRecord]:
        latest: dict[Any, list[RawRecord]] = {}
        for record in records:
            at, name = record.event_time, source.get("in_force") and record.fields.get(source["in_force"])
            if name is None or not source.get("in_force") or at is None or at >= query.window_start:
                continue
            known = latest.get(name, [])
            if not known or at > (known[0].event_time or at):
                latest[name] = [record]
            elif at == known[0].event_time:
                known.append(record)
        return [record for records in latest.values() for record in records]

    def filter_window(self, records: list[RawRecord], query: ReadQuery) -> list[RawRecord]:
        kept: list[RawRecord] = []
        for record in records:
            time = record.event_time
            if time is not None and not (query.window_start <= time <= query.window_end):
                continue
            kept.append(record)
        return kept

    def collapse_records(self, source: dict[str, Any], records: list[RawRecord]) -> list[RawRecord]:
        spec = source["collapse"]
        rows = [
            (
                r.locator["index"],
                str(r.fields.get(spec["message"], "")),
                r.event_time.isoformat() if r.event_time else None,
                r.fields,
            )
            for r in records
        ]
        by_index = {r.locator["index"]: r for r in records}
        collapsed: list[RawRecord] = []
        limit = int(spec.get("sample_limit", 5000))
        for group in collapse(
            rows,
            tuple(spec["keys"]),
            tuple(spec.get("track", [])),
            tuple(spec.get("sample", [])),
            (spec["split"], int(spec.get("split_limit", 12))) if spec.get("split") else None,
        ):
            first = by_index[group.indices[0]]
            last = by_index[group.indices[-1]]
            merged = {name: first.fields.get(name) for name in spec["keys"]}
            if spec.get("split") and group.split_value is not None:
                merged[spec["split"]] = group.split_value
            merged.update(
                {
                    "template": group.template,
                    "count": len(group.indices),
                    "first_time": first.fields.get(source["event_time"]),
                    "last_time": last.fields.get(source["event_time"]),
                    "examples": group.examples,
                    **{f"{name}s": values[:20] for name, values in group.extras.items()},
                    **(
                        {"samples": group.samples[:limit], "samples_complete": len(group.samples) <= limit}
                        if spec.get("sample")
                        else {}
                    ),
                }
            )
            collapsed.append(
                RawRecord(
                    source_type=first.source_type,
                    locator={
                        "file": source["file"],
                        "index": group.indices[0],
                        "indices": group.indices,
                        **self.members(source["file"], group.indices),
                    },
                    fields=merged,
                    allow=[
                        *spec["keys"],
                        *([spec["split"]] if spec.get("split") else []),
                        "template",
                        "count",
                        "first_time",
                        "last_time",
                        "examples",
                        *[f"{name}s" for name in spec.get("track", [])],
                        *(["samples", "samples_complete"] if spec.get("sample") else []),
                    ],
                    text_fields=["template", "examples"],
                    origin_key=f"{source['name']}:{first.fields.get('service')}:"
                    + "|".join(str(i) for i in group.indices),
                    event_time=first.event_time,
                    observation_time=last.observation_time,
                    original_offset=first.original_offset,
                    discovered=[],
                    collapse_group={"count": len(group.indices)},
                )
            )
        return collapsed

    def members(self, file: str, indices: list[int]) -> dict[str, Any]:
        places = [p for i in indices if (p := self.provenance.place(file, i))]
        if not places:
            return {}
        return {"source": places[0], "sources": [str(p.get("id")) for p in places[:MEMBERS]]}

    def catalog(self) -> dict[str, str]:
        if self.catalog_types is None:
            try:
                rows = json.loads(
                    read_text_strict(safe_file(self.root, "catalog.json", self.max_file_bytes))
                ).get("assets", [])
                self.catalog_types = {
                    a["name"]: asset_kind(a["type"])
                    for a in rows
                    if isinstance(a, dict)
                    and isinstance(a.get("name"), str)
                    and isinstance(a.get("type"), str)
                }
            except (FileNotFoundError, BundleError, json.JSONDecodeError, KeyError, AttributeError):
                self.catalog_types = {}
        return self.catalog_types

    def workloads(self) -> dict[str, str]:
        if self.workload_types is None:
            known = dict(self.catalog())
            for source in self.mapping.sources if self.mapping else []:
                if source["source_type"] != "task_run":
                    continue
                try:
                    index = self.index_of(source)
                except (FileNotFoundError, BundleError, json.JSONDecodeError):
                    continue
                named = [
                    (held[0], order, name)
                    for order, kind in enumerate(KINDS_OF_WORK)
                    for name, held in index.values.get(kind, {}).items()
                ]
                for _, order, name in sorted(named):
                    known.setdefault(name, KINDS_OF_WORK[order])
            self.workload_types = known
        return self.workload_types

    @staticmethod
    def each_value(
        specs: list[dict[str, Any]], row: dict[str, Any]
    ) -> Iterator[tuple[dict[str, Any], dict[str, Any]]]:
        for spec in specs:
            if "each" not in spec:
                yield spec, row
                continue
            values = get_path(row, spec["each"])
            for value in values[:MAX_EACH] if isinstance(values, list) else []:
                if isinstance(value, str):
                    yield spec, {**row, "item": value}

    def discoveries(self, source: dict[str, Any], record: dict[str, Any]) -> list[Discovery]:
        found: list[Discovery] = []
        for spec, row in self.each_value(source.get("discover", []), record):
            if "name_template" in spec:
                try:
                    name = render_template(spec["name_template"], row)
                except KeyError:
                    continue
                identity = {key: get_path(row, path) for key, path in spec.get("identity", {}).items()}
                if all(identity.values()):
                    found.append(Discovery(name, spec["type"], {"name": name, **identity}))
                continue
            values = get_path(row, spec["name"])
            for value in values if isinstance(values, list) else [values]:
                if not value or not isinstance(value, str):
                    continue
                kind = spec["type"]
                if kind == "@catalog":
                    kind = self.catalog().get(value, "unknown")
                elif kind == "@workload":
                    if value not in self.workloads():
                        continue
                    kind = self.workloads()[value]
                elif "." in kind:
                    kind = str(get_path(row, kind) or "unknown")
                found.append(Discovery(value, kind, {"name": value, "type": kind}))
        return found

    def read_repo(self, query: ReadQuery) -> AdapterResult:
        repo = query.identity.get("repo")
        path = query.identity.get("path")
        revision = query.known_revision
        if not (repo and path):
            return AdapterResult(SourceOutcome.unsupported, notes=["handle has no repository location"])
        if not revision:
            return AdapterResult(SourceOutcome.unsupported, notes=["a known revision is required"])
        relative = f"{self.mapping.repo['root'] if self.mapping else 'repo'}/{repo}/{revision}/{path}"
        try:
            text = read_text_strict(safe_file(self.root, relative))
        except FileNotFoundError:
            return AdapterResult(SourceOutcome.empty, notes=[f"file not available at revision {revision}"])
        except BundleError as error:
            return AdapterResult(SourceOutcome.unavailable, notes=[f"rejected: {error}"])
        lines = text.splitlines()
        limit = int(self.mapping.repo.get("max_lines", 400)) if self.mapping else 400
        center = query.parameters.get("line")

        if isinstance(center, int) and center > 0 and len(lines) > limit:
            start = max(1, center - 8)
            end = min(len(lines), center + 8)
        else:
            start, end = 1, min(len(lines), limit)
        numbered = {str(number): lines[number - 1] for number in range(start, end + 1)}
        record = RawRecord(
            source_type=str(self.mapping.repo["source_type"]) if self.mapping else "repo_file",
            locator={
                "file": relative,
                "lines": [start, end],
                **({"source": place} if (place := self.provenance.repo.get(relative)) else {}),
            },
            locator_key=same_record(place, f"{start}-{end}") if place else None,
            fields={
                "repo": repo,
                "path": path,
                "revision": revision,
                "lines": numbered,
                "line_count": len(lines),
            },
            allow=["repo", "path", "revision", "lines", "line_count"],
            text_fields=[],
            origin_key=f"repo:{repo}:{path}:{revision}:{start}-{end}",
            revision=revision,
            injection_profile="code",
        )
        return AdapterResult(SourceOutcome.ok, records=[record], bytes_read=len(text))


def same_record(place: dict[str, Any], mark: str) -> dict[str, Any]:
    names = ("connector", "provider", "operation", "resource", "id", "revision")
    return {name: place.get(name) for name in names} | {"record": mark}


PLACEHOLDER = re.compile(r"\{([^{}]+)\}")


def render_template(template: str, row: dict[str, Any]) -> str:
    def value_of(match: re.Match[str]) -> str:
        value = get_path(row, match.group(1))
        if value is None:
            raise KeyError(match.group(1))
        return str(value)

    return PLACEHOLDER.sub(value_of, template)


def scan_bundles(root: Path) -> Iterator[Path]:
    if not root.is_dir():
        return
    for child in sorted(root.iterdir()):
        if child.is_symlink() or not child.is_dir():
            continue
        if (child / "manifest.json").is_file() and not BLOCKED_NAME.search(child.name):
            yield child
