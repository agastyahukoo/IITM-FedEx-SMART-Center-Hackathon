import json
import os
from typing import Any

import pytest

from eval.generator.scenarios import Scenario, build
from tests.repair_kit import HARBOR, Lab
from tracer.rehearsal import run
from tracer.rehearsal.plan import Alike, Unparsed, Unready, read_statement, world
from tracer.rehearsal.run import execute
from tracer.worker.analysis import rehearse
from tracer.worker.analysis.rehearse import applied, same_output

BEFORE = {
    "raw.tolls": {"id": "INT64", "lane": "STRING", "pence": "INT64", "pounds": "NUMERIC", "day": "DATE"}
}
NOW = {"raw.tolls": {"id": "INT64", "lane": "STRING", "minor": "INT64", "pounds": "NUMERIC", "day": "DATE"}}
RENAMED = Alike({"minor": "pence"}, {"pence": "INT"})


def tried(
    query: str,
    tables: dict[str, dict[str, str]],
    gone: set[str] = frozenset(),
    alike: Alike = RENAMED,
    zero: bool = False,
) -> dict[str, Any]:  # type: ignore[assignment]
    prepared, _ = world(read_statement(query, None), tables, {g: None for g in gone}, alike, zero, {})
    return execute([prepared])[0]


def compared(query: str, changed: str) -> tuple[dict[str, Any], dict[str, Any], bool | None]:
    before = tried(query, BEFORE)
    now, after = tried(query, NOW, {"pence"}), tried(changed, NOW, {"pence"})
    assert before["ok"], before
    return now, after, same_output(before, after, False) if after["ok"] else None


def test_a_rename_brings_back_the_failure_and_the_right_edit_keeps_the_output() -> None:
    now, after, kept = compared(
        "select lane, sum(pence) as pence from raw.tolls where day >= '2024-01-01' group by lane",
        "select lane, sum(minor) as pence from raw.tolls where day >= '2024-01-01' group by lane",
    )
    assert (now["kind"], now["name"]) == ("missing_column", "pence")
    assert kept is True and 0 < len(after["rows"]) < 8, "groups hold more than one row"


@pytest.mark.parametrize(
    "changed",
    [
        "select id, minor from raw.tolls",
        "select id, pounds as pence from raw.tolls",
        "select id, id as pence from raw.tolls",
        "select id, minor * 100 as pence from raw.tolls",
        "select id, minor as pence from raw.tolls where lane = 'a'",
        "select id, cast(minor as string) as pence from raw.tolls",
        "select distinct 1 as id, minor as pence from raw.tolls",
    ],
)
def test_an_edit_that_changes_the_output_is_told_apart(changed: str) -> None:
    now, _, kept = compared("select id, pence from raw.tolls", changed)
    assert not now["ok"] and kept is False


def test_a_join_and_a_parameter_let_rows_through() -> None:
    tables = {
        "raw.tolls": {"id": "INT64", "lane_id": "STRING", "pence": "INT64"},
        "raw.lanes": {"lane_id": "STRING", "road": "STRING", "open": "BOOL"},
    }
    found = tried(
        "with t as (select * from `raw.tolls` where pence != 0)"
        " select l.road, sum(t.pence) as pence from t join `raw.lanes` as l on t.lane_id = l.lane_id"
        " where l.road = @road group by 1",
        tables,
    )
    assert found["ok"] and found["rows"], found


def test_templates_name_tables_and_values() -> None:
    query = "select id, pence from {{ ref('tolls') }} where day = '{{ ds }}' and lane = {{ var('lane') }}"
    found = tried(query, {"tolls": BEFORE["raw.tolls"]})
    assert found["ok"] and found["rows"], found


def test_an_incremental_model_runs_as_a_full_refresh() -> None:
    query = (
        "{{ config(materialized='incremental') }}\nselect id, pence from {{ ref('tolls') }}"
        "\n{% if is_incremental() %} where day > (select max(day) from {{ this }}) {% endif %}"
    )
    assert len(tried(query, {"tolls": BEFORE["raw.tolls"]})["rows"]) == 8
    with pytest.raises(Unready, match="template logic"):
        tried("select {% for c in cols %} {{ c }}, {% endfor %} id from raw.tolls", BEFORE)


def test_a_zero_divisor_is_an_error_as_it_is_in_the_warehouse() -> None:
    query = "select id, pounds / pence as rate from raw.tolls"
    assert tried(query, BEFORE)["ok"]
    assert tried(query, BEFORE, zero=True)["kind"] == "division"
    assert tried("select id, safe_divide(pounds, pence) as rate from raw.tolls", BEFORE, zero=True)["ok"]


def test_an_unlisted_column_is_assumed_unless_the_failure_names_it() -> None:
    query = "with a as (select * from raw.tolls) select id, booth from a"
    assert tried(query, BEFORE)["ok"]
    assert tried(query, BEFORE, {"booth"})["name"] == "booth"


@pytest.mark.parametrize(
    ("query", "why"),
    [
        ("select * from read_csv('/etc/passwd')", "from a function"),
        ("delete from raw.tolls where true", "only a query"),
        ("drop table raw.tolls", "only a query"),
        ("select id from `raw.{{ suffix }}`", "template"),
        ("select a.b.c.d from raw.tolls a", "nested"),
        ("select x from raw.tolls, unnest(list) as x", "unnests"),
        ("select 1", "reads no table"),
        (
            "select booth from raw.tolls a join raw.other b on a.id = b.id join raw.third c on c.id = a.id",
            "which input",
        ),
    ],
)
def test_what_cannot_be_built_is_said(query: str, why: str) -> None:
    with pytest.raises(Unready, match=why):
        tried(query, BEFORE)


def test_invalid_sql_is_an_outcome() -> None:
    with pytest.raises(Unparsed):
        read_statement("select sum(a) as a) from t", None)


@pytest.mark.parametrize(
    "query",
    [
        "select * from read_text('/etc/hostname')",
        "copy (select 1) to '/tmp/tracer-rehearsal-leak.csv'",
        "attach '/tmp/tracer-rehearsal-leak.db' as leak",
        "install httpfs",
        "set enable_external_access = true",
        "select getenv('SECRET_FOR_TEST')",
    ],
)
def test_the_engine_reaches_nothing(query: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SECRET_FOR_TEST", "canary-9f")
    [found] = execute([{"tables": [], "query": query}])
    assert not found["ok"] and "canary" not in json.dumps(found)
    assert not os.path.exists("/tmp/tracer-rehearsal-leak.csv")


def test_a_query_that_never_ends_is_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run, "SECONDS", 1)
    endless = "select count(*) from range(10000000000) a, range(100000) b"
    try:
        [found] = execute([{"tables": [], "query": endless}])
    except Unready as reason:
        assert "time set aside" in str(reason)
    else:
        assert found["kind"] == "limit"


def test_a_diff_for_another_text_is_refused() -> None:
    diff = "--- a/q.sql\n+++ b/q.sql\n@@ -1,2 +1,2 @@\n select a\n-from t\n+from u"
    assert applied(["select a", "from t"], diff) == ["select a", "from u"]
    with pytest.raises(Unready):
        applied(["select b", "from t"], diff)


def renamed(lab: Lab, name: str) -> Any:
    return lab.investigate(build(Scenario(name, mode="contract_drift", documented=True, names=HARBOR)), name)


def test_a_proposed_query_change_is_rehearsed_and_cited(lab: Lab) -> None:
    seen = renamed(lab, "tried")
    found = seen.advice["rehearsal"]
    assert found["status"] == "confirmed" and found["reproduced"], found
    assert [s["ran"] for s in found["steps"]] == [True, False, True]
    assert HARBOR.old_field in found["steps"][1]["outcome"]
    kinds = {seen.record(i)["source_type"] for i in found["evidence_ids"]}
    assert kinds == {"repo_file", "schema_snapshot"}
    premise = next(p for p in seen.advice["decision"]["premises"] if p["premise_id"] == "rehearsed")
    assert premise["result"] == "supported"
    assert seen.package["challenge"]["status"] == "available"
    assert sum(e["type"] == "change_rehearsed" for e in seen.events) == 1
    for surface in ("report.html", "report.md"):
        assert found["summary"] in seen.surfaces[surface], surface


@pytest.mark.parametrize(
    ("broken", "status"),
    [
        (lambda text: text.replace(f"{HARBOR.new_field} as", "currency as"), "differs"),
        (lambda text: text.replace(HARBOR.new_field, f"{HARBOR.new_field}_x"), "fails"),
    ],
)
def test_an_edit_that_does_not_hold_up_is_withheld(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, broken: Any, status: str
) -> None:
    def spoiled(lines: list[str], diff: str) -> list[str]:
        after = broken("\n".join(applied(lines, diff))).split("\n")
        assert after != applied(lines, diff)
        return after

    monkeypatch.setattr(rehearse, "applied", spoiled)
    seen = renamed(lab, f"spoiled_{status}")
    assert seen.advice["rehearsal"]["status"] == status, seen.advice["rehearsal"]
    assert seen.advice["status"] == "withheld_pending_evidence" and seen.advice["proposed_change"] is None
    assert "made-up rows" in seen.advice["withheld_reason"] or "output" in seen.advice["withheld_reason"]


def test_a_rehearsal_that_breaks_costs_only_itself(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: Any) -> Any:
        raise Unready("the runs did not finish in the time set aside for them")

    monkeypatch.setattr(rehearse, "execute", broken)
    seen = renamed(lab, "broken")
    assert seen.advice["rehearsal"]["status"] == "unavailable"
    assert seen.advice["status"] == "proposed_not_applied"
