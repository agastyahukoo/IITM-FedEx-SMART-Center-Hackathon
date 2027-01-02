"""How separate exports are joined: a tool's own results to its task, and a task to the table it fills."""

from typing import Any

from tracer.ingest.formats import Collected
from tracer.ingest.wrappers import settle_wrappers
from tracer.ingest.writers import settle_writers, tables_written
from tracer.worker.stages.prepare import HEADLINE, headline_of


def run(task: str, status: str = "failed", start: str = "06:00", end: str = "06:10", **more: Any) -> Any:
    times = {"started_at": f"2026-11-02T{start}:00Z", "ended_at": f"2026-11-02T{end}:00Z"}
    return {"task": task, "pipeline": "daily", "status": status, "batch": times["started_at"]} | times | more


def test_a_task_named_after_its_model_takes_the_reason_from_the_tool() -> None:
    into = Collected()
    inner = run("stg_orders", start="06:01", end="06:09", ran_inside="dbt", error="column x not found")
    into.runs += [run("dbt_stg_orders", error="exit code 1"), inner]
    settle_wrappers(into)
    [only] = into.runs
    assert only["task"] == "dbt_stg_orders"
    assert only["error"] == "column x not found"


def test_a_task_that_builds_many_models_keeps_them_as_steps() -> None:
    into = Collected()
    into.runs += [
        run("run_dbt"),
        run("stg_orders", start="06:01", end="06:04", ran_inside="dbt"),
        run("stg_people", "success", start="06:01", end="06:04", ran_inside="dbt"),
    ]
    settle_wrappers(into)
    assert {r["task"] for r in into.runs} == {"run_dbt", "stg_orders", "stg_people"}
    assert ("stg_orders", "run_dbt") in into.edges
    assert into.runs[0]["error"] == "dbt reported that stg_orders failed"
    assert not any("ran_inside" in r for r in into.runs)


def test_a_result_from_another_time_is_left_alone() -> None:
    into = Collected()
    into.runs += [run("dbt_stg_orders"), run("stg_orders", start="09:00", end="09:05", ran_inside="dbt")]
    settle_wrappers(into)
    assert len(into.runs) == 2
    assert not into.edges


def test_the_tables_that_a_query_writes() -> None:
    assert tables_written("insert into mart.daily select * from raw.events") == {"mart.daily"}
    assert tables_written("create or replace table mart.daily as select 1") == {"mart.daily"}
    assert tables_written("select * from raw.events") == set()
    assert tables_written("insert into (") == set()


def test_a_query_file_links_its_task_to_what_it_reads_and_writes() -> None:
    into = Collected()
    into.runs.append(run("build_daily"))
    settle_writers({"sql/daily.sql": "insert into mart.daily select * from raw.events"}, into)
    assert {("raw.events", "build_daily"), ("build_daily", "mart.daily")} <= set(into.edges)


def test_the_description_counts_only_when_it_names_one_task_and_one_table() -> None:
    def read(words: str) -> set[tuple[str, str]]:
        into = Collected()
        into.runs += [run("load_orders"), run("load_people")]
        into.asset("mart.orders", "table")
        into.asset("mart.people", "table")
        into.readme = words
        settle_writers({}, into)
        return set(into.edges)

    assert read("The task load_orders fills mart.orders every day.") == {("load_orders", "mart.orders")}
    assert read("The tasks fill mart.orders and mart.people.") == set()
    assert read("load_orders was late, and mart.orders is important.") == set()


def test_a_headline_is_one_short_sentence() -> None:
    assert headline_of("The key was removed. It is still read by v2.1 of the job.") == "The key was removed."
    assert headline_of("Version 2.1 of the job fails") == "Version 2.1 of the job fails"
    long = headline_of("word " * 80)
    assert len(long) <= HEADLINE and long.endswith("…")
