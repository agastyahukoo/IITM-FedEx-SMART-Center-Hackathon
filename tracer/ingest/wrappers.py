from datetime import timedelta
from typing import Any

from tracer.common.timeutil import parse_ts
from tracer.ingest.formats import Collected
from tracer.ingest.reshape import plain

SLACK = timedelta(seconds=90)


def covers(outer: dict[str, Any], inner: dict[str, Any]) -> bool:
    """Whether the orchestrator task was running for all of the time the tool reports."""
    if not all(r.get(k) for r in (outer, inner) for k in ("started_at", "ended_at")):
        return False
    return bool(
        parse_ts(outer["started_at"]) - SLACK <= parse_ts(inner["started_at"])
        and parse_ts(inner["ended_at"]) <= parse_ts(outer["ended_at"]) + SLACK
    )


def wrapper_of(inner: dict[str, Any], into: Collected) -> dict[str, Any] | None:
    """The one orchestrator task that can have run this model: by its name first, then by its tool."""
    around = [r for r in into.runs if not r.get("ran_inside") and covers(r, inner)]
    model, tool = plain(inner["task"]), plain(inner["ran_inside"])
    named = [r for r in around if f"_{model}_" in f"_{plain(r['task'])}_"]
    found = named or [r for r in around if tool in plain(r["task"]).split("_")]
    return found[0] if len(found) == 1 else None


def settle_wrappers(into: Collected) -> None:
    """Joins what a tool says about its own steps to the orchestrator task that started it.

    An orchestrator only records that its task failed. The tool inside it records which model failed and
    why. A task that is named after one model is the same piece of work, so the two become one run. A task
    that builds many models keeps them apart, and each model is recorded as a step the task depends on.
    """
    inside = [r for r in into.runs if r.get("ran_inside")]
    joined: list[int] = []
    for run in inside:
        outer = wrapper_of(run, into)
        if outer is None:
            continue
        if f"_{plain(run['task'])}_" in f"_{plain(outer['task'])}_":
            if run["status"] == "failed" and outer["status"] == "failed":
                outer["error"] = run.get("error") or outer.get("error")
            joined.append(id(run))
            into.assets.pop(run["task"], None)
            for source, target in [e for e in into.edges if run["task"] in e]:
                edge = into.edges.pop((source, target))
                renamed = [outer["task"] if n == run["task"] else n for n in (source, target)]
                into.edge(renamed[0], renamed[1], edge["kind"], edge["observed_at"])
            into.notes.append(
                f"{run['task']}: the {run['ran_inside']} result is read as part of {outer['task']}"
            )
            continue
        run["batch"] = run.get("batch") or outer.get("batch")
        into.edge(run["task"], outer["task"], "control", outer.get("batch"))
        if run["status"] == "failed" and outer["status"] == "failed":
            outer["error"] = outer.get("error") or f"{run['ran_inside']} reported that {run['task']} failed"
        into.notes.append(f"{run['task']}: run by {outer['task']}, which covers the same time")
    into.runs[:] = [r for r in into.runs if id(r) not in joined]
    for run in into.runs:
        run.pop("ran_inside", None)
