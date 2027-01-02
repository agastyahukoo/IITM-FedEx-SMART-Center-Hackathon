import pytest

from tracer.worker.analysis.rowchange import effects, null_effects

BASE = "select a.id, b.name from orders a left join people b on a.p = b.id where a.status in ('new', 'paid')"


@pytest.mark.parametrize(
    ("after", "direction", "what"),
    [
        (BASE.replace("('new', 'paid')", "('paid')"), "down", "its filter went from"),
        (BASE.replace("('new', 'paid')", "('new', 'paid', 'sent')"), "up", "its filter went from"),
        (BASE + " and a.total > 0", "down", "it gained the filter `a.total > 0`"),
        (BASE.split(" where")[0], "up", "it lost the filter"),
        (BASE.replace("left join", "join"), "down", "went from left to inner"),
        (BASE.replace("select a.id", "select distinct a.id"), "down", "it gained a distinct"),
        (BASE + " limit 100", "down", "it gained a limit"),
        (BASE + " union all select id, name from old_orders", "up", "it reads one source more"),
    ],
)
def test_an_edit_says_which_way_the_rows_go(after: str, direction: str, what: str) -> None:
    found = effects(BASE, after)
    assert found is not None
    assert [e.direction for e in found] == [direction], found
    assert what in found[0].what


@pytest.mark.parametrize(("old", "new", "direction"), [(">= 10", ">= 100", "down"), ("< 50", "< 500", "up")])
def test_a_moved_limit_is_compared_as_a_number(old: str, new: str, direction: str) -> None:
    found = effects(f"select * from t where n {old}", f"select * from t where n {new}")
    assert found and found[0].direction == direction


def test_an_edit_that_leaves_the_rows_alone_says_nothing() -> None:
    assert effects(BASE, BASE.replace("b.name", "upper(b.name) as name")) == []
    assert effects(BASE, "-- a comment\n" + BASE.upper().replace("'NEW', 'PAID'", "'new', 'paid'")) == []


def test_a_filter_rewritten_in_another_way_is_not_guessed_at() -> None:
    found = effects("select * from t where day = '2026-01-01'", "select * from t where date(day) = today")
    assert found == []


def test_appending_instead_of_replacing_adds_rows() -> None:
    found = effects("create or replace table t as select * from s", "insert into t select * from s")
    assert found and [e.direction for e in found] == ["up"]


def test_a_query_that_cannot_be_read_gives_no_result() -> None:
    assert effects("select from where", BASE) is None
    assert null_effects(BASE, "((") is None


def test_edits_that_let_nulls_through() -> None:
    old = "select coalesce(b.fee, 0) as fee from a join b on a.id = b.id"
    found = null_effects(old, "select b.fee as fee from a left join b on a.id = b.id")
    assert found is not None
    assert len(found) == 2
    assert "inner to left" in found[0]
    assert "no longer replaces nulls" in found[1]
