import json
import re

import pytest
import sqlglot
from sqlglot import exp

from tests.repair_kit import HARBOR, Files, Investigated, Lab, files_for
from tests.test_repair_meaning import documented

OLD, NEW, T = HARBOR.old_field, HARBOR.new_field, HARBOR.source_table
PATH = f"repo/{HARBOR.repo}/{HARBOR.reader_rev}/{HARBOR.sql_path}"
FAILS = "§"
TOP = f"with source as (\n  select * from {T}\n  where batch_id = @batch_id\n)\nselect\n  region,\n"
END = "\n  shipping_minor\nfrom source as src\nwhere status != 'void'\n"


SAFE: dict[str, tuple[str, dict[str, str]]] = {
    "alone": (f"{TOP}  src.{OLD},§{END}", {f"  src.{OLD},": f"  src.{NEW} AS {OLD},"}),
    "comment_then_two_on_a_line": (
        f"{TOP}  -- amounts of one crossing\n  tax_minor, src.{OLD},§{END}",
        {f"  tax_minor, src.{OLD},": f"  tax_minor, src.{NEW} AS {OLD},"},
    ),
    "between_two_others": (
        f"{TOP}  tax_minor, src.{OLD}, src.lane,§{END}",
        {f"  tax_minor, src.{OLD}, src.lane,": f"  tax_minor, src.{NEW} AS {OLD}, src.lane,"},
    ),
    "same_alias": (f"{TOP}  src.{OLD} as {OLD},§{END}", {f"  src.{OLD} as {OLD},": f"  src.{NEW} as {OLD},"}),
    "another_alias": (
        f"{TOP}  a, src.{OLD} as fee,§{END}",
        {f"  a, src.{OLD} as fee,": f"  a, src.{NEW} as fee,"},
    ),
    "alias_without_as": (f"{TOP}  src.{OLD} fee,§{END}", {f"  src.{OLD} fee,": f"  src.{NEW} fee,"}),
    "unqualified": (f"{TOP}  lane, {OLD},§{END}", {f"  lane, {OLD},": f"  lane, {NEW} AS {OLD},"}),
    "last_column": (
        f"select\n  region,\n  tax_minor, {OLD}§\nfrom {T}\n",
        {f"  tax_minor, {OLD}": f"  tax_minor, {NEW} AS {OLD}"},
    ),
    "one_line_query": (
        f"select region, {T}.{OLD} from {T} where region != '{OLD}'§\n",
        {
            f"select region, {T}.{OLD} from {T} where region != '{OLD}'": f"select region, {T}.{NEW} AS {OLD} from {T} where region != '{OLD}'"
        },
    ),
    "quoted": (f"{TOP}  src.`{OLD}`,§{END}", {f"  src.`{OLD}`,": f"  src.`{NEW}` AS `{OLD}`,"}),
    "other_case": (
        f"{TOP}  SRC.{OLD.upper()},§{END}",
        {f"  SRC.{OLD.upper()},": f"  SRC.{NEW} AS {OLD.upper()},"},
    ),
    "comment_and_literal_keep_the_name": (
        f"{TOP}  '{OLD}' as field_name, src.{OLD}, -- {OLD} is in pence§{END}",
        {
            f"  '{OLD}' as field_name, src.{OLD}, -- {OLD} is in pence": f"  '{OLD}' as field_name, src.{NEW} AS {OLD}, -- {OLD} is in pence"
        },
    ),
    "block_comment": (
        f"{TOP}  /* {OLD} */ src.{OLD} /* {OLD}, tax */,§{END}",
        {f"  /* {OLD} */ src.{OLD} /* {OLD}, tax */,": f"  /* {OLD} */ src.{NEW} AS {OLD} /* {OLD}, tax */,"},
    ),
    "inside_an_expression": (
        f"{TOP}  round(src.{OLD} / 100, 2) as toll_pounds,§{END}",
        {f"  round(src.{OLD} / 100, 2) as toll_pounds,": f"  round(src.{NEW} / 100, 2) as toll_pounds,"},
    ),
    "field_of_a_struct": (
        f"{TOP}  struct(src.{OLD}, src.lane) as detail,§{END}",
        {f"  struct(src.{OLD}, src.lane) as detail,": f"  struct(src.{NEW} AS {OLD}, src.lane) as detail,"},
    ),
    "also_in_a_filter": (
        f"{TOP}  src.{OLD},§\n  shipping_minor\nfrom source as src\nwhere src.{OLD} > 0\n",
        {f"  src.{OLD},": f"  src.{NEW} AS {OLD},", f"where src.{OLD} > 0": f"where src.{NEW} > 0"},
    ),
    "grouped_by_the_output_name": (
        f"select\n  region,\n  {OLD},§\n  count(*) as crossings\nfrom {T}\ngroup by region, {OLD}\norder by {OLD}\n",
        {f"  {OLD},": f"  {NEW} AS {OLD},"},
    ),
    "join_with_qualified_names": (
        f"select\n  src.region,\n  src.{OLD}, r.{OLD} as rate_pence,§\n  r.lane\nfrom {T} as src\njoin harbor_rates as r on src.region = r.region\n",
        {f"  src.{OLD}, r.{OLD} as rate_pence,": f"  src.{NEW} AS {OLD}, r.{OLD} as rate_pence,"},
    ),
    "inner_query_defines_the_name": (
        f"with shaped as (\n  select region, {OLD}§\n  from {T}\n)\nselect region, {OLD} from shaped\n",
        {f"  select region, {OLD}": f"  select region, {NEW} AS {OLD}"},
    ),
    "passed_through_two_queries": (
        f"with a as (select * from {T}),\nb as (select *, 1 as one from a)\nselect\n  b.region, b.{OLD}§\nfrom b\n",
        {f"  b.region, b.{OLD}": f"  b.region, b.{NEW} AS {OLD}"},
    ),
    "both_halves_of_a_union": (
        f"select region, {OLD} from {T} where region = 'n'§\nunion all\nselect region, {OLD} from {T}\n",
        {
            f"select region, {OLD} from {T} where region = 'n'": f"select region, {NEW} AS {OLD} from {T} where region = 'n'",
            f"select region, {OLD} from {T}": f"select region, {NEW} AS {OLD} from {T}",
        },
    ),
    "template": (
        f"{{{{ config(materialized='table') }}}}\nselect\n  region, src.{OLD},§\n  lane\nfrom {{{{ ref('{T}') }}}} as src\n",
        {f"  region, src.{OLD},": f"  region, src.{NEW} AS {OLD},"},
    ),
}


UNSAFE: dict[str, tuple[str, str]] = {
    "join_without_qualifier": (
        f"select\n  src.region,\n  {OLD},§\n  r.lane\nfrom {T} as src\njoin harbor_rates as r on src.region = r.region\n",
        "which input",
    ),
    "output_passes_every_column": (
        f"select\n  *,\n  {OLD} / 100 as toll_pounds§\nfrom {T}\n",
        "every column",
    ),
    "named_in_except": (
        f"select\n  * except ({OLD}),\n  {OLD} / 100 as toll_pounds§\nfrom {T}\n",
        "every column",
    ),
    "joined_by_name": (
        f"select\n  src.{OLD},§\n  r.lane\nfrom {T} as src\njoin harbor_rates as r using ({OLD})\n",
        "USING",
    ),
    "not_readable": (f"select\n  src.{OLD},§\n  case when from {T} as src\n", "could not be read"),
    "another_query_defines_the_name": (
        f"with shaped as (select region, 1 as {OLD} from {T})\nselect\n  region, shaped.{OLD}§\nfrom shaped\n",
        "does not read",
    ),
}


def with_query(marked: str) -> tuple[str, int]:
    line = next(n for n, text in enumerate(marked.split("\n"), 1) if FAILS in text)
    return marked.replace(FAILS, ""), line


def look(lab: Lab, name: str, marked: str) -> tuple[Investigated, str]:
    text, line = with_query(marked)

    def change(files: Files) -> None:
        files["contracts.json"] = {"contracts": documented()}
        files[PATH] = text
        for job in files["warehouse_jobs.json"]["jobs"]:
            if job.get("error"):
                job["error"].update(line=line, message=f"Unrecognized name: {OLD} at [{line}:3]")

    seen = lab.investigate(files_for("contract_drift", name, change), name)
    assert seen.verdict == "REAL" and seen.diagnosis["failure_class"] == "schema_contract"
    return seen, text


def patched(text: str, diff: str) -> str:
    before, after, at = text.split("\n"), [], 0
    for row in diff.splitlines():
        if hunk := re.match(r"@@ -(\d+)", row):
            start = int(hunk[1]) - 1
            after += before[at:start]
            at = start
        elif row[:1] in " -" and not row.startswith("---"):
            assert before[at] == row[1:], (before[at], row)
            after += [row[1:]] if row[0] == " " else []
            at += 1
        elif row.startswith("+") and not row.startswith("+++"):
            after.append(row[1:])
    return "\n".join(after + before[at:])


def outputs(text: str) -> list[list[str]]:
    plain = re.sub(r"\{\{\s*ref\('(\w+)'\)\s*\}\}", r"\1", text)
    tree = sqlglot.parse_one(re.sub(r"\{\{.*?\}\}", "", plain), read="bigquery")
    return [[p.alias_or_name.lower() for p in s.expressions] for s in tree.find_all(exp.Select)]


@pytest.mark.parametrize("name", SAFE)
def test_the_edit_keeps_every_output_column(lab: Lab, name: str) -> None:
    marked, wanted = SAFE[name]
    seen, text = look(lab, name.replace("_", "-"), marked)
    advice = seen.advice
    assert advice["status"] == "proposed_not_applied", advice["withheld_reason"]
    diff = advice["proposed_change"]["diff"]
    after = patched(text, diff)
    assert after == "\n".join(wanted.get(line, line) for line in text.split("\n"))
    assert outputs(after) == outputs(text)

    before_text, after_text = re.fullmatch(
        r"before: (.*)\nafter: (.*)", advice["before_after"], re.S
    ).groups()
    assert before_text in text and after_text in after and before_text != after_text
    promised = re.search(r"output name (\S+?)[,.]", advice["description"])
    if promised:
        assert promised[1].lower() in outputs(after)[0] + outputs(after)[-1]
    for surface in ("report.md", "report.html"):
        assert NEW in seen.surfaces[surface]


@pytest.mark.parametrize("name", UNSAFE)
def test_an_edit_that_cannot_be_shown_safe_is_withheld(lab: Lab, name: str) -> None:
    marked, said = UNSAFE[name]
    seen, _ = look(lab, name.replace("_", "-"), marked)
    advice = seen.advice
    assert advice["status"] == "withheld_pending_evidence"
    assert advice["proposed_change"] is None and advice["before_after"] is None
    assert said in advice["withheld_reason"], advice["withheld_reason"]
    assert advice["prerequisites"], "the reader has to learn what would allow an edit"
    assert not re.search(rf"(?i){NEW}\s+as\b", json.dumps(advice))


def test_a_file_that_was_read_only_in_part_is_not_edited(lab: Lab) -> None:
    filler = "\n".join(f"  column_{n}," for n in range(600))
    seen, text = look(lab, "long-file", f"select\n{filler}\n  src.{OLD},§\n  lane\nfrom {T} as src\n")
    assert len(text.split("\n")) > 600
    assert seen.advice["status"] == "withheld_pending_evidence" and seen.advice["proposed_change"] is None
    assert "part of the file" in seen.advice["withheld_reason"]


def test_a_type_conversion_keeps_the_output_name(lab: Lab) -> None:
    text, line = with_query(f"{TOP}  lane, src.{OLD},§{END}")

    def change(files: Files) -> None:
        files["contracts.json"] = {"contracts": []}
        files[PATH] = text
        for column in files["schema_snapshots.json"]["snapshots"][1]["columns"]:
            if column["name"] == NEW:
                column.update(name=OLD, type="string")
        message = f"No matching signature for operator + for argument types: STRING, INT64 at {OLD}"
        for run in files["pipeline_runs.json"]["runs"]:
            if run.get("status") == "failed" and run.get("error"):
                run["error"] = message
        for job in files["warehouse_jobs.json"]["jobs"]:
            if job.get("error"):
                job["error"].update(line=line, message=message)

    seen = lab.investigate(files_for("contract_drift", "cast-name", change), "cast-name")
    assert seen.diagnosis["leading_mechanism"] == "field_type_changed_at_source"
    after = patched(text, seen.advice["proposed_change"]["diff"])
    assert outputs(after) == outputs(text)
    assert re.search(rf"  lane, CAST\(src\.{OLD} AS \w+\) AS {OLD},", after)
