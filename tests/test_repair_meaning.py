import json
import re
from collections.abc import Callable
from typing import Any

import pytest

from tests.fakes import RoleScriptedClient
from tests.repair_kit import HARBOR, Files, Investigated, Lab, files_for

OLD, NEW = HARBOR.old_field, HARBOR.new_field
SAME = {"type": "integer", "unit": "GBP pence", "scale": 1, "nullable": False}
NOTE = f"{OLD} was renamed to {NEW}. The old name is no longer emitted."

Row = dict[str, Any]


def contract(
    version: str, effective: str, fields: list[Row], note: str = "", asset: str | None = None
) -> Row:
    return {
        "contract_id": f"ct-tolls-{version}",
        "asset": asset or HARBOR.source_table,
        "version": version,
        "effective": effective,
        "fields": fields,
        "migration_note": note,
    }


def documented(old: Row | None = None, new: Row | None = None, note: str = NOTE) -> list[Row]:
    return [
        contract("7", "2026-11-02T00:00:00Z", [{"name": OLD} | SAME | (old or {})]),
        contract(
            "8",
            "2026-12-14T08:55:00Z",
            [{"name": NEW, "replaces": OLD, "equivalent_to": OLD} | SAME | (new or {})],
            note,
        ),
    ]


def with_contracts(rows: list[Row], more: Callable[[Files], None] | None = None) -> Callable[[Files], None]:
    def change(files: Files) -> None:
        files["contracts.json"] = {"contracts": rows}
        if more:
            more(files)

    return change


def look(lab: Lab, name: str, change: Callable[[Files], None]) -> Investigated:
    seen = lab.investigate(files_for("contract_drift", name, change), name)

    assert seen.verdict == "REAL" and seen.diagnosis["failure_class"] == "schema_contract"
    assert seen.diagnosis["cause_grade"] == "High" and OLD in seen.diagnosis["root_cause_statement"]
    return seen


def is_proposed(seen: Investigated) -> None:
    advice = seen.advice
    assert advice["status"] == "proposed_not_applied" and advice["advice_grade"] == "High"
    diff = advice["proposed_change"]["diff"]
    changed = [line for line in diff.splitlines() if line[:1] in "+-" and line[:3] not in {"+++", "---"}]
    assert changed == [f"-    src.{OLD} as {OLD},", f"+    src.{NEW} as {OLD},"]


def is_withheld(seen: Investigated, *said: str) -> None:
    advice = seen.advice
    assert advice["status"] == "withheld_pending_evidence"
    assert advice["proposed_change"] is None and advice["before_after"] is None
    text = json.dumps(advice)
    assert not re.search(rf"(?i){NEW}\s+(?:as|in place of|instead of)\b|\bto {NEW}\b", text)
    assert not re.search(r"(?i)\b(?:multiply|divide|coalesce|cast)\b|once confirmed, the edit", text)
    for word in said:
        assert word in advice["withheld_reason"], advice["withheld_reason"]
        assert word in seen.surfaces["report.html"]
    assert f"src.{NEW}" not in seen.surfaces["report.html"] + seen.surfaces["report.md"]


def test_two_documented_versions_that_agree_give_a_minimal_proposal(lab: Lab) -> None:
    seen = look(lab, "documented", with_contracts(documented()))
    is_proposed(seen)
    cited = {
        seen.record(i)["values"].get("version") for i in seen.advice["evidence_ids"] if i.startswith("E")
    }
    assert {"7", "8"} <= cited, "the reviewer has to see the records that prove the equality"


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ({"type": "INT64"}, {"type": "integer"}),
        ({"unit": "GBP pence"}, {"unit": " gbp  Pence"}),
        ({"scale": "1"}, {"scale": 1.0}),
        ({"nullable": True}, {"nullable": True}),
    ],
)
def test_the_same_value_in_another_spelling_is_still_equal(lab: Lab, old: Row, new: Row) -> None:
    is_proposed(look(lab, "respelled", with_contracts(documented(old, new))))


def test_the_earlier_field_can_be_described_in_the_new_version(lab: Lab) -> None:
    field = {"name": NEW, "replaces": OLD, "equivalent_to": OLD, "previous": dict(SAME)} | SAME
    is_proposed(
        look(lab, "previous-block", with_contracts([contract("8", "2026-12-14T08:55:00Z", [field], NOTE)]))
    )


NEGATED = (
    "NOT the same unit. Amount changed from cents to whole dollars, scale changed, and nulls are now allowed."
)


def test_the_reported_case_is_withheld(lab: Lab) -> None:

    def change(files: Files) -> None:
        [row] = files["contracts.json"]["contracts"]
        row["fields"][0].update(unit="USD dollars", nullable=True)
        row["migration_note"] = NEGATED

    seen = look(lab, "dollars", change)
    is_withheld(seen, "unit")


@pytest.mark.parametrize(
    ("new", "said"),
    [
        ({"unit": "GBP pounds"}, ("unit", "GBP pence", "GBP pounds")),
        ({"unit": "EUR cents"}, ("unit", "EUR cents")),
        ({"scale": 100}, ("scale", "100")),
        ({"nullable": True}, ("null",)),
        ({"type": "string"}, ("type",)),
    ],
)
def test_one_property_that_differs_is_enough_to_withhold(lab: Lab, new: Row, said: tuple[str, ...]) -> None:
    seen = look(lab, "one-differs", with_contracts(documented(new=new)))
    is_withheld(seen, *said)
    assert "differ" in seen.advice["withheld_reason"] or "disagree" in seen.advice["withheld_reason"]


@pytest.mark.parametrize("missing", ["unit", "nullable"])
@pytest.mark.parametrize("sides", ["old", "new", "both"])
def test_a_value_that_is_not_documented_is_not_equal(lab: Lab, missing: str, sides: str) -> None:
    rows = documented()
    for row in rows if sides == "both" else rows[:1] if sides == "old" else rows[1:]:
        row["fields"][0].pop(missing)
    seen = look(lab, "one-missing", with_contracts(rows))
    is_withheld(seen, "null" if missing == "nullable" else missing, "not documented")


def test_a_scale_named_on_one_side_only_is_not_equal(lab: Lab) -> None:
    rows = documented()
    rows[0]["fields"][0].pop("scale")
    is_withheld(look(lab, "scale-once", with_contracts(rows)), "scale", "not documented")


def test_a_bare_currency_does_not_say_the_scale(lab: Lab) -> None:
    rows = documented({"unit": "GBP"}, {"unit": "GBP"})
    for row in rows:
        row["fields"][0].pop("scale")
    is_withheld(look(lab, "bare-currency", with_contracts(rows)), "scale", "not documented")


def test_an_unknown_type_is_not_equal(lab: Lab) -> None:
    def untyped(files: Files) -> None:
        for snapshot in files["schema_snapshots.json"]["snapshots"]:
            for column in snapshot["columns"]:
                if column["name"] in {OLD, NEW}:
                    column.pop("type")

    rows = documented()
    for row in rows:
        row["fields"][0].pop("type")
    is_withheld(look(lab, "untyped", with_contracts(rows, untyped)), "type", "not documented")


@pytest.mark.parametrize(
    "note",
    [
        NEGATED,
        f"{OLD} is now {NEW}. It isn't the same scale.",
        f"{NEW} replaces {OLD}; amounts were converted to pounds.",
        "Values are no longer in pence.",
        "The meaning of the amount differs for refunds.",
        "Null is now allowed for exempt vehicles.",
    ],
)
def test_a_note_that_contradicts_the_fields_blocks_the_proposal(lab: Lab, note: str) -> None:
    is_withheld(look(lab, "contradicted", with_contracts(documented(note=note))), "note")


@pytest.mark.parametrize(
    "note",
    [
        NOTE,
        "The unit did not change.",
        "Same unit, same scale and null policy.",
        f"Name changed from {OLD} to {NEW}.",
        "",
    ],
)
def test_a_note_that_agrees_or_says_nothing_blocks_nothing(lab: Lab, note: str) -> None:
    is_proposed(look(lab, "agreeing-note", with_contracts(documented(note=note))))


def test_a_note_alone_proves_nothing(lab: Lab) -> None:
    seen = look(lab, "words-only", lambda files: None)
    is_withheld(seen, "unit", "not documented", OLD)


def test_two_versions_in_force_at_once_that_disagree_are_not_settled(lab: Lab) -> None:
    rows = documented()
    twin = contract(
        "8b", "2026-12-14T08:55:00Z", [{"name": NEW, "replaces": OLD} | SAME | {"unit": "GBP pounds"}]
    )
    for order in (rows + [twin], [twin, *rows]):
        is_withheld(look(lab, "twins", with_contracts(order)), "disagree")


def test_the_version_in_force_for_the_batch_decides(lab: Lab) -> None:
    later = contract(
        "9", "2026-12-14T08:58:00Z", [{"name": NEW, "replaces": OLD} | SAME | {"unit": "GBP pounds"}]
    )
    is_withheld(look(lab, "newer", with_contracts([*documented(), later])), "unit", "GBP pounds")
    future = later | {"effective": "2026-12-14T09:20:00Z"}
    is_proposed(look(lab, "future", with_contracts([*documented(), future])))


def test_a_contract_that_was_not_in_force_yet_proves_nothing(lab: Lab) -> None:
    rows = documented()
    rows[1]["effective"] = "2026-12-14T09:20:00Z"
    is_withheld(look(lab, "not-yet", with_contracts(rows)))


def test_the_contract_of_another_table_proves_nothing(lab: Lab) -> None:
    rows = [row | {"asset": "harbor_other_tolls"} for row in documented()]
    is_withheld(look(lab, "other-table", with_contracts(rows)))


def test_two_fields_that_claim_the_old_name_are_ambiguous(lab: Lab) -> None:
    rows = documented()
    rows[1]["fields"].append({"name": "toll_total", "replaces": OLD} | SAME)

    def extra(files: Files) -> None:
        files["schema_snapshots.json"]["snapshots"][1]["columns"].append(
            {"name": "toll_total", "type": "integer"}
        )

    is_withheld(look(lab, "two-heirs", with_contracts(rows, extra)), "toll_total")


def test_another_added_field_does_not_hide_a_documented_replacement(lab: Lab) -> None:
    def extra(files: Files) -> None:
        files["schema_snapshots.json"]["snapshots"][1]["columns"].append(
            {"name": "lane_code", "type": "string"}
        )

    is_proposed(look(lab, "unrelated-field", with_contracts(documented(), extra)))


def test_a_table_that_contradicts_its_contract_is_not_settled(lab: Lab) -> None:
    def retyped(files: Files) -> None:
        for column in files["schema_snapshots.json"]["snapshots"][1]["columns"]:
            if column["name"] == NEW:
                column["type"] = "float"

    is_withheld(look(lab, "table-disagrees", with_contracts(documented(), retyped)), "type")


def test_withheld_advice_names_the_field_that_appeared(lab: Lab) -> None:
    seen = look(lab, "no-contract", with_contracts([]))
    is_withheld(seen, OLD)
    assert NEW in seen.advice["description"]


def test_a_model_is_not_asked_to_word_withheld_advice(lab: Lab) -> None:
    said = f"Read {NEW} as {OLD} and confirm the totals."
    reply = {"response_type": "code_change", "description": said, "rollback": said, "validation": [said]}
    client = RoleScriptedClient(
        {"adviser": [reply | {"scope": "x", "target": "x", "proposed_grade": "High"}]}
    )
    files = files_for("contract_drift", "words-model", lambda files: None)
    seen = lab.investigate(files, "words-model", model=client)
    assert client.roles and "adviser" not in client.roles
    is_withheld(seen, "unit")
    assert all(said not in text for text in [json.dumps(seen.package), *seen.surfaces.values()])


@pytest.mark.parametrize(
    ("change", "proposed"), [({}, True), ({"unit": "GBP pounds"}, False), ({"scale": 100}, False)]
)
def test_a_type_is_converted_only_while_nothing_else_changed(lab: Lab, change: Row, proposed: bool) -> None:

    def as_text(files: Files) -> None:
        for column in files["schema_snapshots.json"]["snapshots"][1]["columns"]:
            if column["name"] == NEW:
                column.update(name=OLD, type="string")
        message = f"No matching signature for operator + for argument types: STRING, INT64 at {OLD}"
        for run in files["pipeline_runs.json"]["runs"]:
            if run.get("status") == "failed" and run.get("error"):
                run["error"] = message
        for job in files["warehouse_jobs.json"]["jobs"]:
            if job.get("error"):
                job["error"]["message"] = message

    rows = [
        contract("7", "2026-11-02T00:00:00Z", [{"name": OLD} | SAME]),
        contract("8", "2026-12-14T08:55:00Z", [{"name": OLD} | SAME | {"type": "string"} | change]),
    ]
    files = files_for("contract_drift", "as-text", with_contracts(rows, as_text))
    seen = lab.investigate(files, "as-text")
    assert seen.verdict == "REAL" and seen.diagnosis["leading_mechanism"] == "field_type_changed_at_source"
    assert (seen.advice["proposed_change"] is not None) is proposed
    if proposed:
        cited = {seen.record(i)["source_type"] for i in seen.advice["proposed_change"]["evidence_ids"]}
        assert cited == {"repo_file", "schema_snapshot"}
    else:
        assert "CAST(" not in json.dumps(seen.advice)
        assert next(iter(change)) in seen.advice["description"]


@pytest.mark.parametrize(
    ("note", "blocks"),
    [
        ("Units differ between regions.", True),
        ("The currency was changed to EUR.", True),
        ("Amounts are now in whole dollars.", True),
        ("This is not the same unit.", True),
        ("The scale hasn't changed.", False),
        ("Renamed without any change of unit.", False),
        (f"{OLD} is now called {NEW}.", False),
        ("The old name is no longer emitted.", False),
        ("See the release page.", False),
    ],
)
def test_which_notes_speak_of_a_changed_property(note: str, blocks: bool) -> None:
    from tracer.worker.analysis.equivalence import note_problem

    assert (note_problem(note, {OLD, NEW}) is not None) is blocks
