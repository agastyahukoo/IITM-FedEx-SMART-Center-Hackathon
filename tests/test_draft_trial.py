import json
from pathlib import Path
from typing import Any

import pytest

from tracer.rehearsal.draft import try_draft

CASES = Path(__file__).resolve().parent.parent / "desktop/cases"


def opened(name: str) -> tuple[dict[str, Any], str, str]:
    package = json.loads((CASES / name / "package.json").read_text())
    code = next(e for e in package["evidence"]["records"] if e["source_type"] == "repo_file")
    lines = sorted(code["values"]["lines"].items(), key=lambda pair: int(pair[0]))
    return package, code["evidence_id"], "\n".join(text for _, text in lines)


def fixed(text: str) -> str:
    return text.replace("src.net_cents as", "src.net_amount_minor as")


@pytest.mark.parametrize(
    ("edit", "status"),
    [
        (lambda text: text, "fails"),
        (fixed, "confirmed"),
        (lambda text: fixed(text).replace("    region,\n", ""), "differs"),
        (lambda text: fixed(text) + "\nwhere where", "fails"),
        (lambda text: fixed(text).replace("\n", "\r\n"), "confirmed"),
    ],
)
def test_a_draft_is_judged_by_what_it_returns(edit: Any, status: str) -> None:
    package, evidence_id, text = opened("verified-rename")
    before = json.dumps(package, sort_keys=True)
    result = try_draft(package, evidence_id, edit(text))
    assert result.status == status
    assert [s.step for s in result.steps] == ["before", "now", "changed"]
    assert result.steps[-1].title == "With your draft"
    assert json.dumps(package, sort_keys=True) == before


def test_a_field_with_another_meaning_does_not_pass_as_the_same_output() -> None:
    package, evidence_id, text = opened("freight-conflict")
    result = try_draft(package, evidence_id, fixed(text))
    assert result.status == "differs"
    assert "No record proves what net_amount_minor means" in result.assumptions[0]


@pytest.mark.parametrize(
    "draft",
    [
        "drop table zephyr_raw_orders",
        "select * from read_csv('/etc/passwd')",
        "copy (select 1) to '/tmp/out.csv'",
        "attach 'other.db'",
        "select 1 as one",
    ],
)
def test_a_draft_that_is_not_a_query_on_recorded_tables_is_not_run(
    draft: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    package, evidence_id, _ = opened("verified-rename")
    ran: list[Any] = []
    monkeypatch.setattr("tracer.rehearsal.draft.execute", lambda worlds: ran.append(worlds) or [])
    result = try_draft(package, evidence_id, draft)
    assert result.status == "unavailable" and not result.steps
    assert not any("query" in w and draft in w["query"] for worlds in ran for w in worlds)


def test_only_a_whole_query_file_of_the_investigation_can_be_tried() -> None:
    package, evidence_id, text = opened("verified-rename")
    assert "not among the records" in try_draft(package, "E9999", text).summary
    code = next(e for e in package["evidence"]["records"] if e["evidence_id"] == evidence_id)
    code["values"]["line_count"] = 400
    assert "only a part" in try_draft(package, evidence_id, text).summary
    code["values"] |= {"path": "jobs/load.py", "line_count": 21}
    assert "only a query file" in try_draft(package, evidence_id, text).summary
