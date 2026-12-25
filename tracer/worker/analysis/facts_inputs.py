"""What an input gained: more rows than usual, or a column that the reader did not expect."""

import re
import statistics
from collections.abc import Iterable
from datetime import datetime

from tracer.domain.evidence import Evidence
from tracer.worker.analysis.anomaly import detect
from tracer.worker.analysis.facts import FactContext, FactResult, amount, fact, schema_pair, upstream_of
from tracer.worker.analysis.runs import batch_of

VOLUME = re.compile(
    r"(?i)^(?:(?:input|total|daily|new)_)?(?:rows?|records?|messages?|events?|files?|bytes|volume|size)"
    r"(?:_(?:count|counts|total|processed|written|loaded|ingested|read|in|bytes|mb|gb|tb))*$"
)
LEAST_GROWTH = 1.5
STAR = re.compile(r"(?i)\bselect\s+(?:distinct\s+)?(?:\w+\.)?\*(?!\s*(?:except|replace)\b)")
AMBIGUOUS = (
    re.compile(r"(?i)\bcolumn (?:name |reference )?[`\"'\[]?([\w.]+)[`\"'\]]? is ambiguous"),
    re.compile(
        r"(?i)\bambiguous (?:column|name|reference)(?: name| reference)?(?: to column name)?:? [`\"'\[]?([\w.]+)"
    ),
    re.compile(r"(?i)\breference [`\"'\[]?([\w.]+)[`\"'\]]? is ambiguous"),
)


def inputs_of(fc: FactContext) -> list[str]:
    """The tables that the failing step reads, by its jobs and by lineage."""
    component = str(fc.state.locations.get("first_failing_component") or "")
    named = [str(t) for j in fc.failing_jobs() for t in j.values.get("referenced_tables") or []]
    named += [fc.input_name() or "", *upstream_of(fc.state, component, 2)]
    return [n for n in dict.fromkeys(named) if n]


def volumes(fc: FactContext, table: str) -> dict[str, list[tuple[datetime, float, Evidence]]]:
    found: dict[str, list[tuple[datetime, float, Evidence]]] = {}
    end = fc.failed_by()

    def take(record: Evidence, metric: str, value: object) -> None:
        if record.event_time is None or isinstance(value, bool) or not isinstance(value, int | float):
            return
        if VOLUME.match(metric) and (end is None or record.event_time <= end):
            found.setdefault(metric, []).append((record.event_time, float(value), record))

    for sample in fc.book.of_type("metric_sample"):
        if sample.values.get("asset") == table and not sample.values.get("column"):
            take(sample, str(sample.values.get("metric") or ""), sample.values.get("value"))
    for manifest in fc.book.of_type("batch_manifest"):
        if fc.book.name_of(manifest) == table and batch_of(manifest) is not None:
            for metric, value in manifest.values.items():
                take(manifest, metric, value)
    return found


@fact(
    "input_volume_jump",
    "The input of the failing run was far larger than its recent batches.",
    (("metrics.query", "input_table"), ("data.profile.get", "input_table")),
)
def input_volume_jump(fc: FactContext) -> FactResult:
    checked: list[str] = []
    batch = fc.target_batch()
    for table in inputs_of(fc):
        for metric, series in sorted(volumes(fc, table).items()):
            series.sort(key=lambda s: s[0])
            *history, (_, observed, latest) = series
            if batch is not None and (of := batch_of(latest)) is not None and of != batch:
                continue  # the newest reading belongs to another batch
            before = [v for _, v, _ in history]
            ids = [e.evidence_id for _, _, e in series]
            result = detect(before, observed, 1.0, reported=True)
            if result.coverage_gap or not before:
                continue
            checked += ids
            usual = statistics.median(before)
            if result.flagged and usual > 0 and observed >= LEAST_GROWTH * usual:
                times = observed / usual
                name = metric.replace("_", " ")
                return FactResult(
                    True,
                    [ids[-1], *ids[-4:-1]],
                    f"{table} is {times:.1f} times its usual size",
                    {
                        "table": table,
                        "metric": metric,
                        "observed": observed,
                        "usual": usual,
                        "times": round(times, 1),
                    },
                    f"The {name} of {table} was {number(observed)}, about {times:.1f} times the usual {number(usual)}.",
                )
    if not checked:
        return FactResult(None, note="no record gives the size of the input over several batches")
    return FactResult(False, checked[-4:], "the input had its usual size")


def number(value: float) -> str:
    return f"{value:,.0f}" if value == int(value) or value >= 1000 else amount("", value)


def first_match(patterns: Iterable[re.Pattern[str]], text: str) -> str | None:
    return next((m.group(1).rsplit(".", 1)[-1] for p in patterns if (m := p.search(text))), None)


def shapes_of(fc: FactContext, table: str) -> list[tuple[Evidence, set[str]]]:
    end = fc.failed_by()
    return [
        (s, {str(c["name"]).lower() for c in s.values.get("columns") or [] if c.get("name")})
        for s in fc.book.of_type("schema_snapshot")
        if fc.book.name_of(s) == table and (end is None or s.event_time is None or s.event_time <= end)
    ]


@fact(
    "joined_input_gained_same_name",
    "One input gained a column whose name another input of the same query already had, and the query does not say which it means.",
    (("warehouse.schema.get", "input_table"),),
)
def joined_input_gained_same_name(fc: FactContext) -> FactResult:
    text = fc.error_text()
    if not text:
        return FactResult(None, note="the failing run recorded no error text")
    name = first_match(AMBIGUOUS, text)
    if name is None:
        return FactResult(False, note="the error text reports something else")
    tables = {
        t: s
        for t in {fc.book.name_of(e) for e in fc.book.of_type("schema_snapshot")}
        if t and (s := shapes_of(fc, t))
    }
    gained = [
        t
        for t, s in tables.items()
        if len(s) > 1 and name.lower() in s[-1][1] and name.lower() not in s[0][1]
    ]
    held = [
        t for t, s in tables.items() if t not in gained and all(name.lower() in columns for _, columns in s)
    ]
    if len(gained) != 1 or len(held) != 1:
        return FactResult(None, note=f"the schemas read do not show which input gained {name}")
    [new], [old] = gained, held
    ids = [tables[new][0][0].evidence_id, tables[new][-1][0].evidence_id, tables[old][-1][0].evidence_id]
    return FactResult(
        True,
        [*ids, *fc.cite_symptom("query")[0][:1]],
        f"{new} gained {name}, which {old} already had",
        {"field": name, "added_to": new, "held_by": old},
        f"{new} gained a column {name}, a name that {old} already had, so the query no longer says which one it means.",
    )


@fact(
    "input_gained_field",
    "The input has a field at the failure that it did not have at the healthy run, and lost none.",
    (("warehouse.schema.get", "input_table"),),
)
def input_gained_field(fc: FactContext) -> FactResult:
    pair = schema_pair(fc)
    if pair is None:
        return FactResult(None, note="schema snapshots for both runs are not available")
    old, new = ({str(c["name"]) for c in s.values.get("columns") or [] if c.get("name")} for s in pair)
    added, ids = sorted(new - old), [s.evidence_id for s in pair]
    if not added or old - new:
        return FactResult(False, ids, "no field was only added")
    return FactResult(
        True,
        ids,
        f"added: {', '.join(added)}",
        {"fields": added},
        f"{fc.input_name()} gained {', '.join(added)}.",
    )


@fact(
    "reader_takes_every_field",
    "The reader selects every column of its input, so a new column passes straight into its output.",
    (("repo.file_at_revision", "reader_file"),),
)
def reader_takes_every_field(fc: FactContext) -> FactResult:
    code = fc.reader_code()
    if code is None:
        return FactResult(None, note="the code of the reader was not read")
    lines = sorted((int(k), str(v)) for k, v in code.values.get("lines", {}).items())
    joined = "\n".join(text for _, text in lines)
    match = STAR.search(joined)
    if match is None:
        return FactResult(False, [code.evidence_id], "the reader names its columns")
    line = lines[joined.count("\n", 0, match.end() - 1)][0]
    return FactResult(
        True,
        [code.evidence_id],
        f"line {line} selects every column",
        {"line": line},
        f"Line {line} of {code.values.get('path')} selects every column of its input.",
    )
