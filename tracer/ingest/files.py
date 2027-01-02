import re
import tomllib
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import sqlglot
import yaml
from sqlglot import exp

from tracer.common.levels import ERROR_LEVELS
from tracer.common.readings import timestamp
from tracer.ingest.formats import NAME_STAMP, Collected
from tracer.ingest.reshape import plain

CONFIG_SUFFIXES = {".yaml", ".yml", ".json", ".toml", ".ini", ".cfg", ".conf", ".properties", ".env"}
CODE_SUFFIXES = {".sql", ".sqlx", ".py", ".scala", ".java"}
FENCE = re.compile(r"^```([\w+\-]*)[^\n]*\n(.*?)^```\s*$", re.MULTILINE | re.DOTALL)
TABLE = re.compile(r"(?:^\|.*\|[ \t]*\n)+", re.MULTILINE)
OLD = {"before", "old", "previous", "prev", "healthy", "good", "baseline", "original", "bak", "orig"}
NEW = {"after", "new", "current", "failing", "bad", "now", "changed", "latest"}
REPO = "provided"
AS_PROVIDED = "as-provided"
PAIR = re.compile(r"(?i)[\s._\-/]*\b(" + "|".join(sorted(OLD | NEW)) + r")\b[\s._\-/]*")
PIN_SUFFIXES = {".txt", ".lock", ".in"}
PINNED = re.compile(
    r"^\s*([A-Za-z][\w.\-]*)(?:\[[^\]]*\])?\s*(?:==|>=|<=|~=|=|>|<)\s*([\w.*+!\-]+)(?:\s*[;#].*)?$"
)
STAMP = re.compile(r"\d{4}-?\d{2}-?\d{2}(?:T[\d:\-]+Z?)?")
SPACED = re.compile(r"^([A-Za-z][\w.\-]*)\s+(\S.*?)\s*$")
ASSIGNMENT = re.compile(r"^\s*(?:export\s+)?([\w.\-]+)\s*[=:]\s*(.*?)\s*$")


SIDE_SUFFIXES = {f".{word}" for word in OLD | NEW} | {".bak", ".orig"}


def typed(relative: str) -> Path:
    """The name without a trailing side, so that `app.conf.before` is read as a `.conf` file."""
    path = Path(relative)
    return path.with_suffix("") if path.suffix.lower() in SIDE_SUFFIXES and path.stem else path


def side_of(relative: str) -> tuple[str, str] | None:
    name = typed(relative)
    marked = Path(relative).suffix[1:] if name != Path(relative) else ""
    spaced = re.sub(r"_", " ", f"{name.with_suffix('')} {marked}")
    match = PAIR.search(spaced)
    if match is None:
        return None
    side = "old" if match.group(1).lower() in OLD else "new"
    return PAIR.sub(" ", spaced, count=1).strip(), side


def pinned(text: str) -> dict[str, str]:
    lines = [line for line in text.splitlines() if line.strip() and not line.lstrip().startswith(("#", "-"))]
    found = [m for line in lines if (m := PINNED.match(line))]
    return {m.group(1): m.group(2) for m in found} if lines and len(found) * 2 > len(lines) else {}


def parsed(path: Path, text: str) -> Any:
    suffix = typed(str(path)).suffix.lower()
    if suffix in PIN_SUFFIXES:
        return pinned(text) or None
    try:
        if suffix in {".yaml", ".yml", ".json"}:
            return yaml.safe_load(text)
        if suffix == ".toml":
            return tomllib.loads(text)
    except (yaml.YAMLError, tomllib.TOMLDecodeError, ValueError, RecursionError):
        return None
    pairs = [
        (m.group(1), m.group(2))
        for line in text.splitlines()
        if (m := ASSIGNMENT.match(line)) and line[:1] not in "#;"
    ]
    if not pairs and suffix in {".conf", ".properties", ".cfg"}:
        pairs = [(m.group(1), m.group(2)) for line in text.splitlines() if (m := SPACED.match(line))]
    return dict(pairs) or None


def flat(data: Any, prefix: str = "") -> dict[str, str]:
    if isinstance(data, dict):
        found: dict[str, str] = {}
        for key, item in data.items():
            found |= flat(item, f"{prefix}.{key}" if prefix else str(key))
        return found
    if isinstance(data, list):
        if all(not isinstance(i, dict | list) for i in data):
            return {prefix: ", ".join(str(i) for i in data)}
        found = {}
        for index, item in enumerate(data):
            name = item.get("name") if isinstance(item, dict) else None
            found |= flat(item, f"{prefix}.{name or index}")
        return found
    return {prefix: "" if data is None else str(data)}


def pairs_of(files: dict[str, str]) -> dict[str, dict[str, str]]:
    sides: dict[str, dict[str, str]] = {}
    dated: dict[str, list[tuple[str, str]]] = {}
    for relative in files:
        if typed(relative).suffix.lower() in CODE_SUFFIXES:
            continue
        if found := side_of(relative):
            sides.setdefault(found[0], {})[found[1]] = relative
        elif stamps := STAMP.findall(relative):
            dated.setdefault(STAMP.sub(" ", relative), []).append((stamps[-1].replace("-", ""), relative))
    for copies in dated.values():
        if len(copies) > 1:
            ordered = [relative for _, relative in sorted(copies)]
            changed = [
                (a, b)
                for a, b in zip(ordered, ordered[1:], strict=False)
                if files[a].strip() != files[b].strip()
            ]
            if changed:
                old, new = changed[-1]
                sides[NAME_STAMP.sub("", Path(new).stem) or str(Path(new).parent)] = {"old": old, "new": new}
    return sides


def workload_for(about: str, revision: str | None, into: Collected) -> str | None:
    words = f"_{plain(about)}_"
    names = {n for r in into.runs for n in (r["task"], r["pipeline"])}
    named = [n for n in names if f"_{plain(n)}_" in words]
    if named:
        return str(max(named, key=lambda n: (any(r["task"] == n for r in into.runs), len(n), n)))
    ran = [r for r in into.runs if revision and str(r.get("code_revision") or "-")[:7] == revision[:7]]
    if ran:
        return str(ran[0]["pipeline"])
    pipelines = {r["pipeline"] for r in into.runs}
    return str(pipelines.pop()) if len(pipelines) == 1 else None


def failure_text(run: dict[str, Any], into: Collected) -> str:
    begun, ended = str(run.get("started_at") or ""), str(run.get("ended_at") or "9999")
    logged = [
        str(e["message"])
        for e in into.logs
        if plain(str(e["service"])) in {plain(run["task"]), plain(run["pipeline"])}
        and e.get("severity") in ERROR_LEVELS
        and begun <= str(e.get("ts")) <= ended
    ]
    return "\n".join([str(run.get("error") or ""), *logged])


def columns_in(data: Any) -> bool:
    if isinstance(data, dict):
        data = next((v for k, v in data.items() if plain(k) in {"columns", "fields", "schema"}), None)
        data = data.get("fields", data) if isinstance(data, dict) else data
    return (
        isinstance(data, list)
        and bool(data)
        and all(isinstance(c, dict) and {"name", "type"} <= {plain(k) for k in c} for c in data)
    )


def first_use(relative: str, target: str | None, into: Collected) -> str | None:
    at = ordered_by_name(relative, into)
    if at is None or not at.endswith("T00:00:00Z") or side_of(relative):
        return at
    same_day = [r for r in into.runs if r["task"] == target and str(r["started_at"])[:10] == at[:10]]
    ended = [str(r.get("ended_at") or r["started_at"]) for r in same_day if r["status"] == "success"]
    later = [r for r in into.runs if r["task"] == target and r["status"] == "failed" and r["started_at"] > at]
    return max(ended) if ended and later else at


def config_pairs(files: dict[str, str], into: Collected) -> set[str]:
    used: set[str] = set()
    for name, pair in pairs_of(files).items():
        if len(pair) != 2 or columns_in(parsed(Path(pair["new"]), files[pair["new"]])):
            continue
        old, new = (flat(parsed(Path(pair[s]), files[pair[s]])) for s in ("old", "new"))
        old.pop("", None)
        new.pop("", None)
        differing = [k for k in sorted({*old, *new}) if old.get(k) != new.get(k)]
        if not old or not new or not differing:
            continue
        used |= set(pair.values())
        stem = plain(Path(name).stem)
        target = next(
            (r["task"] for r in into.runs if stem and stem in plain(r["task"])), None
        ) or workload_for(f"{name}\n{files[pair['new']]}", None, into)
        known = {(d.get("setting"), str(d.get("new_value"))) for d in into.deployments if d.get("setting")}
        changed_at = first_use(pair["new"], target, into)
        for setting in differing[:20]:
            if (setting, str(new.get(setting))) in known:
                continue
            into.deployments.append(
                {
                    "deploy_id": f"{pair['new']}:{setting}",
                    "target": target or Path(name).stem.strip(),
                    "kind": "dependency" if typed(pair["new"]).suffix.lower() in PIN_SUFFIXES else "config",
                    "deployed_at": changed_at,
                    "time_basis": "file name; the time of the change is not recorded",
                    "files": [pair["new"]],
                    "setting": setting,
                    "previous_value": old.get(setting),
                    "new_value": new.get(setting),
                    "summary": f"{setting} differs between {pair['old']} and {pair['new']}",
                }
            )
        into.notes.append(
            f"{pair['old']} and {pair['new']}: compared, {len(differing)} settings differ; no record says when they changed"
        )
    return used


JINJA = re.compile(r"\{\{\s*(?:ref|source)\(\s*(['\"][^)]*)\)\s*\}\}")

JINJA_ASIDE = re.compile(r"\{\{\s*config\(.*?\)\s*\}\}|\{%.*?%\}|\{#.*?#\}", re.DOTALL)
JINJA_VALUE = re.compile(r"\{\{.*?\}\}", re.DOTALL)
TEMPLATED = "templated_value"


def plain_sql(text: str) -> str:
    """The query without its templating: `ref` and `source` become table names, the rest a placeholder."""
    named = JINJA.sub(lambda m: ".".join(p.strip(" '\"") for p in m.group(1).split(",")), text)
    return JINJA_VALUE.sub(TEMPLATED, JINJA_ASIDE.sub(" ", named))


def tables_read(text: str) -> set[str]:
    try:
        parsed_sql = [s for s in sqlglot.parse(plain_sql(text), read="bigquery") if s is not None]
    except sqlglot.errors.SqlglotError:
        return set()
    found: set[str] = set()
    for statement in parsed_sql:
        names = {t.alias_or_name for t in statement.find_all(exp.CTE)}
        target = statement.this if isinstance(statement, exp.Insert | exp.Create | exp.Merge) else None
        written = set(target.find_all(exp.Table)) if isinstance(target, exp.Expression) else set()
        found |= {
            f"{t.db}.{t.name}" if t.db else t.name
            for t in statement.find_all(exp.Table)
            if t.name and (t.db or t.name not in {*names, TEMPLATED}) and t not in written
        }
    return found


def link_query(text: str, task: str, into: Collected) -> None:
    known = {plain(n): n for n in into.assets}
    for table in sorted(tables_read(text)):
        name = known.get(plain(table), table)
        into.asset(name, "table")
        into.edge(name, task, "data", None)


def code_files(files: dict[str, str], into: Collected) -> dict[str, str]:
    kept: dict[str, str] = {}
    known = {str(r["code_revision"]) for r in into.runs if r.get("code_revision")}
    known |= {str(d[k]) for d in into.deployments for k in ("revision", "previous_revision") if d.get(k)}
    for relative, text in files.items():
        path = Path(relative)
        if path.suffix.lower() not in CODE_SUFFIXES or side_of(relative):
            continue
        at = next((n for n, part in enumerate(path.parts[:-1]) if part in known), None)
        if at is not None:
            revision, inside = path.parts[at], "/".join(path.parts[at + 1 :])
            kept[f"{REPO}/{revision}/{inside}"] = text
            tie_revision(inside, revision, text, into)
            into.notes.append(f"{relative}: code read at revision {revision}, the directory it is kept in")
            continue
        kept[f"{REPO}/{AS_PROVIDED}/{relative}"] = text
        stem, tied = plain(path.stem), 0
        for run in into.runs:
            if run["status"] != "failed":
                continue
            named = path.name in failure_text(run, into)
            if named or stem in {plain(run["task"]), plain(run["task"].split(".")[-1])}:
                run["code_file"] = {"repo": REPO, "path": relative}
                run["code_revision"] = run.get("code_revision") or AS_PROVIDED
                if path.suffix.lower() in {".sql", ".sqlx"}:
                    link_query(text, run["task"], into)
                kept[f"{REPO}/{run['code_revision']}/{relative}"] = text
                tied += 1
        into.notes.append(
            f"{relative}: code kept as provided"
            + (f", tied to {tied} failed runs" if tied else ", no run names it")
            + "; its revision is not recorded"
        )
    return kept


def tie_revision(path: str, revision: str, text: str, into: Collected) -> None:
    name = Path(path)
    for run in into.runs:
        if str(run.get("code_revision") or "") != revision:
            continue
        if name.name in failure_text(run, into) or plain(name.stem) == plain(str(run["task"]).split(".")[-1]):
            run["code_file"] = {"repo": REPO, "path": path}
            if run["status"] == "failed" and name.suffix.lower() in {".sql", ".sqlx"}:
                link_query(text, run["task"], into)


def filled_in(old: str, new: str, whole: str) -> tuple[str, str] | None:
    """Both versions of a file in full, from the lines a change shows and a copy of the changed file."""
    was, now, copy = old.splitlines(), new.splitlines(), whole.splitlines()
    if len(now) > len(copy) or any(
        n.strip() and n.strip() != c.strip() for n, c in zip(now, copy, strict=False)
    ):
        return None
    before: list[str] = []
    for op, i1, i2, j1, j2 in SequenceMatcher(None, now, was, autojunk=False).get_opcodes():
        before += copy[i1:i2] if op == "equal" else was[j1:j2]
    before += copy[len(now) :]
    return "\n".join(before) + "\n", "\n".join(copy) + "\n"


def patched_code(into: Collected) -> dict[str, str]:
    kept: dict[str, str] = {}
    provided = {
        k.removeprefix(f"{REPO}/{AS_PROVIDED}/"): v
        for k, v in into.code.items()
        if k.startswith(f"{REPO}/{AS_PROVIDED}/")
    }
    for path, sha, parent, old, new in into.patched:
        name = Path(path)
        copies = [
            v for k, v in provided.items() if path == k or path.endswith(f"/{k}") or k.endswith(f"/{path}")
        ]
        in_full = filled_in(old, new, copies[0]) if len(copies) == 1 else None
        old, new = in_full or (old, new)
        failed = [
            r
            for r in into.runs
            if r["status"] == "failed"
            and (name.name in failure_text(r, into) or plain(name.stem) == plain(r["task"].split(".")[-1]))
        ]
        healthy = [
            r for r in into.runs if r["status"] == "success" and r["task"] in {f["task"] for f in failed}
        ]
        after = str(failed[-1].get("code_revision") or sha or "changed") if failed else sha or "changed"
        before = next(
            (
                str(r["code_revision"])
                for r in reversed(healthy)
                if r.get("code_revision") not in (None, after)
            ),
            parent or (f"before-{sha[:10]}" if sha else "previous"),
        )
        if sha and after[:7] != sha[:7]:
            continue
        kept |= {f"{REPO}/{before}/{path}": old, f"{REPO}/{after}/{path}": new}
        for change in into.deployments:
            if sha and change.get("revision") == sha:
                change["previous_revision"] = change.get("previous_revision") or before
                change["repo"] = change.get("repo") or REPO
        for run in failed:
            run |= {"code_file": {"repo": REPO, "path": path}, "code_revision": after}
        for run in healthy:
            run |= {
                "code_file": {"repo": REPO, "path": path},
                "code_revision": run.get("code_revision") or before,
            }
        into.notes.append(
            f"{path}: read in full at revisions {before} and {after}, from the change and the copy provided"
            if in_full
            else f"{path}: only the lines shown in the change are known, at revisions {before} and {after}"
        )
    return kept


def settle_targets(into: Collected) -> None:
    for change in into.deployments:
        about = change.pop("about", "")
        if change.get("target"):
            continue
        files = change.get("files") or []
        change["target"] = workload_for(about, change.get("revision"), into) or (
            Path(files[0]).stem if files else "repository"
        )


def document_parts(text: str) -> tuple[str, list[tuple[str, str, Any]]]:
    parts: list[tuple[str, str, Any]] = []

    def heading(at: int) -> str:
        above = re.findall(r"^#+\s*(.+?)\s*$", text[:at], re.MULTILINE)
        return plain(above[-1]) if above else "document"

    for block in FENCE.finditer(text):
        parts.append((heading(block.start()), block.group(1).lower() or "text", block.group(2)))
    prose = FENCE.sub("\n", text)
    for table in TABLE.finditer(prose):
        rows = [
            [c.strip().strip("`") for c in line.strip().strip("|").split("|")]
            for line in table.group().splitlines()
        ]
        if len(rows) > 2 and all(re.fullmatch(r":?-+:?", c) for c in rows[1]):
            named = heading(text.find(table.group().splitlines()[0]))
            parts.append((named, "table", [dict(zip(rows[0], row, strict=False)) for row in rows[2:]]))
    return TABLE.sub("\n", prose).strip(), parts


def ordered_by_name(relative: str, into: Collected) -> str | None:
    if stamps := STAMP.findall(relative):
        raw = stamps[-1]
        return timestamp(raw if "-" in raw[:5] else f"{raw[:4]}-{raw[4:6]}-{raw[6:]}")
    side = side_of(relative)
    failed = sorted((r for r in into.runs if r["status"] == "failed"), key=lambda r: r["started_at"])
    if side is None or not failed:
        return None
    if side[1] == "new":
        return str(failed[0]["started_at"])
    healthy = [
        r["started_at"] for r in into.runs if r["status"] == "success" and r["task"] == failed[0]["task"]
    ]
    return max((str(h) for h in healthy if h < failed[0]["started_at"]), default=None)
