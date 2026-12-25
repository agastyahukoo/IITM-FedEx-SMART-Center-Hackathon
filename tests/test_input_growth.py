"""What happens to a reader when an input grows, or gains a column nobody told it about."""

from typing import Any

import pytest

from tests.repair_kit import Files, Investigated, Lab
from tests.test_proposal_rules import files_of
from tracer.worker.analysis.rewrite import Source, Unsafe, leave_out_columns, qualify_column

USUAL = [41200, 40100, 42050, 41800, 40900, 41500]
SEVEN = "2026-12-08T05:30:00Z"


def with_rows(files: Files, values: list[int]) -> Files:
    rows = files["batch_manifests.json"]["manifests"]
    assert len(rows) == len(values)
    for manifest, value in zip(rows, values, strict=True):
        manifest["row_count"] = value
    return files


def out_of_memory(values: list[int], changed: str | None = None) -> Files:
    files = with_rows(files_of("if_executor_memory_lowered"), values)
    if changed is None:
        files["deployments.json"]["deployments"] = []
    else:
        files["deployments.json"]["deployments"][0]["deployed_at"] = changed
    return files


def joined(query: str, error: str, line: int, gained: str = "amount", kept: str = "policy_no") -> Files:
    files = files_of("sc_second_input_renamed")
    [path] = [p for p in files if p.endswith(".sql")]
    files[path] = query
    before = [{"name": "policy_no", "type": "STRING"}, {"name": "holder", "type": "STRING"}]
    for snapshot in files["schema_snapshots.json"]["snapshots"]:
        if snapshot["table"] == "quartz_raw_policies":
            late = "05:40" in snapshot["captured_at"]
            held = [c for c in before if not late or c["name"] in {kept, "holder"}]
            snapshot["columns"] = [*held, *([{"name": gained, "type": "NUMERIC"}] if late else [])]
    for run in files["pipeline_runs.json"]["runs"]:
        if run["status"] == "failed":
            run["error"] = error
    for job in files["warehouse_jobs.json"]["jobs"]:
        if job["state"] == "FAILED":
            job["error"] = {"message": error, "line": line}
    return files


def mechanism(seen: Investigated) -> str | None:
    found = seen.diagnosis["leading_mechanism"]
    return str(found) if found else None


JOIN = (
    "SELECT\n  claim_id,\n  holder,\n  amount\nFROM quartz_raw_claims c\n"
    "JOIN quartz_raw_policies p ON p.policy_no = c.policy_ref\n"
)


def test_a_batch_far_above_its_usual_size_explains_the_lack_of_memory(lab: Lab) -> None:
    seen = lab.investigate(out_of_memory([*USUAL, 214000]), "jump")
    assert mechanism(seen) == "input_growth_exhausted_resources"
    cause = seen.diagnosis["root_cause_statement"]
    assert "214,000" in cause and "5.2 times" in cause and "memory limits" in cause
    assert (
        seen.advice["response_type"] == "infrastructure_correction" and seen.advice["proposed_change"] is None
    )
    guard = seen.package["prevention"]
    assert guard["kind"] == "metric" and guard["quiet"] >= 3


@pytest.mark.parametrize("last", [42300, 47000, 58000])
def test_an_ordinary_batch_does_not(lab: Lab, last: int) -> None:
    seen = lab.investigate(out_of_memory([*USUAL, last]), f"plain{last}")
    assert mechanism(seen) == "resource_limit_reached"


def test_a_lowered_limit_and_a_large_batch_are_both_named(lab: Lab) -> None:
    seen = lab.investigate(out_of_memory([*USUAL, 214000], SEVEN), "both")
    assert "spark_executor_memory" in seen.advice["description"] and seen.diagnosis["cause_grade"] != "High"
    assert any(h["relation"] == "competes" for h in seen.package["investigation"]["hypotheses"])


@pytest.mark.parametrize(
    "error",
    [
        "Column name amount is ambiguous at [4:3]",
        'ERROR: column reference "amount" is ambiguous LINE 4: amount',
    ],
)
def test_a_name_that_a_second_input_gained_is_tied_to_the_first(lab: Lab, error: str) -> None:
    seen = lab.investigate(joined(JOIN, error, 4), "same_name")
    assert mechanism(seen) == "added_field_made_name_ambiguous"
    change = seen.advice["proposed_change"]
    assert change["operation"] == "qualify_name" and "+  c.amount" in change["diff"]
    assert seen.advice["rehearsal"]["status"] == "confirmed", seen.advice["rehearsal"]
    assert seen.package["prevention"]["kind"] == "schema"
    assert seen.package["challenge"]["status"] == "available"


def test_a_name_that_both_inputs_always_had_is_not_blamed_on_the_schema(lab: Lab) -> None:
    files = joined(JOIN, "Column name amount is ambiguous at [4:3]", 4)
    for snapshot in files["schema_snapshots.json"]["snapshots"]:
        if snapshot["table"] == "quartz_raw_policies" and len(snapshot["columns"]) == 2:
            snapshot["columns"].append({"name": "amount", "type": "NUMERIC"})
    seen = lab.investigate(files, "always")
    assert mechanism(seen) != "added_field_made_name_ambiguous" and seen.advice["proposed_change"] is None


STARRED = "INSERT INTO quartz_claims\nSELECT *\nFROM quartz_raw_policies\n"
WIDTH = "Inserted row has wrong column count; Has 3, expected 2 at [2:1]"


def test_a_new_column_that_a_star_passes_on_is_left_out(lab: Lab) -> None:
    seen = lab.investigate(joined(STARRED, WIDTH, 2), "star")
    assert mechanism(seen) == "added_field_passed_into_output"
    change = seen.advice["proposed_change"]
    assert change["operation"] == "leave_out_field" and "+SELECT * EXCEPT (amount)" in change["diff"]
    assert seen.advice["rehearsal"]["status"] == "confirmed", seen.advice["rehearsal"]


def test_a_replaced_column_is_not_taken_for_an_added_one(lab: Lab) -> None:
    seen = lab.investigate(joined(STARRED, WIDTH, 2, kept="nothing"), "swapped")
    assert mechanism(seen) != "added_field_passed_into_output" and seen.advice["proposed_change"] is None


HELD: dict[str, Any] = {"a": {"id", "amount"}, "b": {"id"}}


def qualified(query: str, line: int = 1) -> str:
    return "\n".join(qualify_column(Source(query.split("\n")), line, "a", "amount", HELD).lines)


def test_only_the_unqualified_uses_of_one_name_change() -> None:
    assert (
        qualified(
            "select amount, sum(amount) over () s, x.id from a x join b on x.id = b.id where amount > 1"
        )
        == "select x.amount, sum(x.amount) over () s, x.id from a x join b on x.id = b.id where x.amount > 1"
    )
    assert qualified("select a.amount, amount as n from a join b using (id)") == (
        "select a.amount, a.amount as n from a join b using (id)"
    )


@pytest.mark.parametrize(
    "query",
    [
        "select amount from a x join a y on x.id = y.id",
        "select amount from b",
        "select x.amount from a x join b on x.id = b.id",
    ],
)
def test_a_name_with_no_single_owner_is_left_alone(query: str) -> None:
    with pytest.raises(Unsafe):
        qualified(query)


def test_a_star_is_narrowed_only_when_it_is_the_only_one_and_reads_one_table() -> None:
    def narrowed(query: str) -> str:
        return "\n".join(leave_out_columns(Source(query.split("\n")), 1, "a", ["n1", "n 2"]).lines)

    assert narrowed("select * from a where x = 2 * 3") == "select * EXCEPT (n1, `n 2`) from a where x = 2 * 3"
    assert narrowed("select distinct * from a") == "select distinct * EXCEPT (n1, `n 2`) from a"
    for query in (
        "select * from a join b using (id)",
        "with t as (select * from a) select * from t",
        "select * except (id) from a",
        "select a.* from a",
        "select count(*) from a",
    ):
        with pytest.raises(Unsafe):
            narrowed(query)
