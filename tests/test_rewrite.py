import re
from typing import Any

import pytest

from tracer.worker.analysis.facts import column_refs
from tracer.worker.analysis.rewrite import Source, Unsafe, cast_column, guard_divisor, rename_column


def renamed(text: str, line: int = 1, **more: Any) -> str:
    rewrite = rename_column(Source(text.split("\n")), line, "shop.raw", "qty", "units", **more)
    after = "\n".join(rewrite.lines)
    assert rewrite.before in text and rewrite.after in after and rewrite.before != rewrite.after
    return after


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("select qty from shop.raw", "select units AS qty from shop.raw"),
        ("select r.qty q from p.shop.raw r", "select r.units q from p.shop.raw r"),
        ("select raw.qty from `p.shop.raw`", "select raw.units AS qty from `p.shop.raw`"),
        ("select shop.raw.qty from shop.raw", "select shop.raw.units AS qty from shop.raw"),
        ("select sum(qty) from raw", "select sum(units) from raw"),
        ("select 'qty' k, qty -- qty\nfrom raw", "select 'qty' k, units AS qty -- qty\nfrom raw"),
        ("select if(qty > 0, qty, 0) as qty from raw", "select if(units > 0, units, 0) as qty from raw"),
        (
            "select distinct qty from raw order by qty desc",
            "select distinct units AS qty from raw order by qty desc",
        ),
        (
            "select lane, sum(qty) as n from raw group by lane having sum(qty) > 1",
            "select lane, sum(units) as n from raw group by lane having sum(units) > 1",
        ),
        (
            "select lane from raw qualify row_number() over (partition by lane order by qty) = 1",
            "select lane from raw qualify row_number() over (partition by lane order by units) = 1",
        ),
        (
            "select o.id from orders o where exists (select 1 from raw where raw.qty > o.qty)",
            "select o.id from orders o where exists (select 1 from raw where raw.units > o.qty)",
        ),
        ("select qty.unit from raw", "select units.unit from raw"),
        ("insert into t (qty) select qty from raw", "insert into t (qty) select units AS qty from raw"),
        ("create table t as select qty from raw", "create table t as select units AS qty from raw"),
        (
            "select qty from raw;\nselect qty from other",
            "select units AS qty from raw;\nselect qty from other",
        ),
    ],
)
def test_the_name_is_changed_where_the_input_is_read(before: str, after: str) -> None:
    assert renamed(before) == after


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("select qty from raw, other", "which input"),
        ("select x.qty from (select 1 as qty) x join raw on true", "does not read"),
        ("select rec.qty from raw", "does not read"),
        ("select -- qty\n1 from raw", "does not read"),
        ("select * from raw where qty > 0", "every column"),
        ("select raw.* from raw where qty > 0", "every column"),
        ("select qty from", "could not be read"),
        ("select qty from raw pivot(sum(qty) for lane in ('a'))", "pivots"),
        ("select 1; select qty from raw", "more than one statement"),
        ("select round(qty) as qty, 1 from raw order by abs(qty)", "output"),
    ],
)
def test_an_open_question_stops_the_edit(text: str, why: str) -> None:
    with pytest.raises(Unsafe, match=re.escape(why)):
        renamed(text)


def test_recorded_columns_settle_which_table_owns_a_bare_name() -> None:
    text = "select qty from raw join other on raw.id = other.id"
    assert renamed(text, columns_of={"other": {"id", "lane"}}).startswith("select units AS qty from raw")
    with pytest.raises(Unsafe):
        renamed(text, columns_of={"other": {"id", "qty"}})


def test_a_star_of_another_table_does_not_stop_the_edit() -> None:
    assert renamed("select raw.qty, o.* from raw join other o on raw.id = o.id").startswith(
        "select raw.units AS qty, o.*"
    )


@pytest.mark.parametrize(
    ("first", "total", "line"), [(5, 7, 6), (1, 90, 2), (5, 90, 6)], ids=["no start", "no end", "neither"]
)
def test_a_query_that_was_read_in_part_is_not_edited(first: int, total: int, line: int) -> None:
    source = Source(["select", "  qty", "from raw"], first, total)
    with pytest.raises(Unsafe, match="part of the file"):
        rename_column(source, line, "raw", "qty", "units")


def test_a_complete_statement_inside_a_partial_read_can_be_edited() -> None:
    source = Source(["select 1;", "select qty", "from raw;", "select"], 5, 90)
    assert rename_column(source, 6, "raw", "qty", "units").lines[1] == "select units AS qty"


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("select lane, qty from raw", "select lane, CAST(qty AS INT64) AS qty from raw"),
        ("select r.qty as n from raw r", "select CAST(r.qty AS INT64) as n from raw r"),
        ("select sum(qty) as n from raw", "select sum(CAST(qty AS INT64)) as n from raw"),
        ("select struct(qty) as s from raw", "select struct(CAST(qty AS INT64) AS qty) as s from raw"),
    ],
)
def test_a_conversion_keeps_the_output_name(before: str, after: str) -> None:
    assert cast_column(Source([before]), 1, "qty", "INT64").lines == [after]


@pytest.mark.parametrize("text", ["select qty, qty + 1 from raw", "select cast(qty as int64) q from raw"])
def test_a_conversion_that_is_not_clear_is_not_offered(text: str) -> None:
    with pytest.raises(Unsafe):
        cast_column(Source([text]), 1, "qty", "INT64")


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("select a / b as r from raw", "select a / NULLIF(b, 0) as r from raw"),
        (
            "select a / count(b) as r, 'x/y' as t from raw -- a/b",
            "select a / NULLIF(count(b), 0) as r, 'x/y' as t from raw -- a/b",
        ),
    ],
)
def test_a_zero_divisor_is_guarded_in_code_only(before: str, after: str) -> None:
    assert guard_divisor(Source([before]), 1).lines == [after]


@pytest.mark.parametrize(
    "text",
    ["select 'a / b' as t from raw", "select a / b, c / d from raw", "select a / nullif(b, 0) from raw"],
)
def test_a_division_that_is_not_clear_is_left_alone(text: str) -> None:
    with pytest.raises(Unsafe):
        guard_divisor(Source([text]), 1)


@pytest.mark.parametrize(
    ("line", "path", "read"),
    [
        ('        "visitor": row["visitor_ref"],', "enrich/transform.py", True),
        ("    ref = row.visitor_ref", "enrich/transform.py", True),
        ("    df.select('visitor_ref')", "enrich/transform.py", True),
        ('    run("select visitor_ref from clicks")', "enrich/transform.py", True),
        ("    row = load()  # visitor_ref was here", "enrich/transform.py", False),
        ('    log("the visitor_ref is gone")', "enrich/transform.py", False),
        ("  row.visitorRef, // visitor_ref", "src/Enrich.scala", False),
        ("  src.visitor_ref as visitor,", "models/clicks.sql", True),
        ("  'visitor_ref' as label,", "models/clicks.sql", False),
        ("  visitor -- not visitor_ref", "models/clicks.sql", False),
    ],
)
def test_a_line_reads_a_field_in_the_way_of_its_language(line: str, path: str, read: bool) -> None:
    assert ("visitor_ref" in column_refs(line, path)[0]) is read
