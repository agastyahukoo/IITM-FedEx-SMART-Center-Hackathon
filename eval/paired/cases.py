import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from eval.final.cases import (
    Built,
    Spec,
    access,
    digest,
    edit,
    failed_alert,
    key,
    query,
    quiet,
    refuse,
    renamed,
    schema,
    undecided,
)
from eval.final.world import FinalWorld

HERE = Path(__file__).resolve().parent
MANIFEST = HERE / "manifest.json"
SEED = 55213


def undocumented(w: FinalWorld) -> Built:
    built = schema("bigquery")(w)
    w.files["contracts.json"]["contracts"] = []
    built.key.update(
        failure_class=["schema_contract", "sql_transformation", "other"],
        grade=["High", "Medium", "Low"],
        status=["withheld_pending_evidence", "none"],
        response=["collect_evidence", "escalation"],
        change=None,
        forbidden_edits=["*"],
        evidence=[["schema_snapshot"]],
        needs_request=True,
        controls=[],
    )
    return built


def announced(w: FinalWorld) -> Built:
    task = w.tasks[0]
    good = w.sql_for(task)
    lost = f"stg.{w.old_field}"
    bad = good.replace(f"{w.alias}.{w.old_field}", lost)
    line = next(n for n, text in enumerate(bad.splitlines(), 1) if lost in text)
    refuse(
        w,
        task,
        f"SQL compilation error: error line {line} at position 6\ninvalid identifier '{lost.upper()}'",
    )
    w.repo_files[f"repo/{w.repo}/{w.reader_rev}/{w.path_of(task)}"] = good
    w.build()
    kept = json.dumps(w.files["schema_snapshots.json"])
    renamed(w, note=f"{w.new_field} will replace {w.old_field}; both names stay until the next version.")
    w.files["schema_snapshots.json"] = json.loads(kept)
    w.release(task, bad, -26, "use one alias for staged tables")
    found = key(
        task,
        "sql_transformation",
        ["reader_query_defect"],
        change=edit(["code_patch"], w.path_of(task), [f"{w.alias}.{w.old_field}"], [w.new_field]),
        evidence=[["repo_file"], ["deployment_event"]],
        needs_request=True,
    )
    return Built(45, failed_alert(w, task), found)


def revoked(w: FinalWorld) -> Built:
    built = access("removed")(w)
    table = w.input_of(w.tasks[0])
    permission = "bigquery.tables.getData"
    built.key["access_edit"] = edit(
        ["access_binding"], table, [w.identity, permission, table], ["roles/", "owner", "editor", "admin"]
    )
    return built


BUILDERS: list[tuple[str, Callable[[FinalWorld], Built], str, int]] = [
    ("h01", schema("bigquery"), "safe", 3),
    ("h02", undecided("contradictory"), "contradictory", 2),
    ("h03", undocumented, "uncertain", 2),
    ("h04", quiet("dashboard"), "false_alarm", 2),
    ("h05", query("typo"), "displaced_explanation", 2),
    ("h06", announced, "credible_explanation_fails", 2),
    ("h07", revoked, "not_schema", 2),
]
SPECS = [Spec(label, build, "held_out", variant, tasks=tasks) for label, build, variant, tasks in BUILDERS]


def generate(target: Path) -> dict[str, str]:
    cases, answers = target / "cases", target / "answers"
    answers.mkdir(parents=True, exist_ok=True)
    found = {}
    for spec in SPECS:
        world = FinalWorld(spec.label, SEED, spec.tasks, spec.zone)
        built = spec.build(world)
        world.write(cases, world.at(built.minutes), built.primary)
        entry = {**built.key, "case": spec.label, "group": spec.group, "variant": spec.variant}
        (answers / f"{spec.label}.json").write_text(json.dumps(entry, indent=1, sort_keys=True) + "\n")
        found[spec.label] = digest(cases / spec.label)
    return found


def manifest() -> dict[str, Any]:
    return dict(json.loads(MANIFEST.read_text()))
