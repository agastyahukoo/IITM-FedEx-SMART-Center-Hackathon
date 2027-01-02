"""Says whether an edit to a query makes it return more rows or fewer, from the query alone."""

from dataclasses import dataclass
from typing import Literal

import sqlglot
from sqlglot import exp

from tracer.worker.analysis.rewrite import without_templates

Direction = Literal["down", "up"]


@dataclass(frozen=True)
class Effect:
    direction: Direction
    what: str


def parsed(text: str) -> exp.Expression | None:
    try:
        found = [s for s in sqlglot.parse(without_templates(text)[0], read="bigquery") if s is not None]
    except (sqlglot.errors.SqlglotError, RecursionError):
        return None
    return found[-1] if found and isinstance(found[-1], exp.Expression) else None


def conjuncts(tree: exp.Expression) -> dict[str, exp.Expression]:
    """Every condition that a row has to meet, by its text."""
    found: dict[str, exp.Expression] = {}
    for clause in [*tree.find_all(exp.Where), *tree.find_all(exp.Having), *tree.find_all(exp.Qualify)]:
        whole = clause.this
        parts = list(whole.flatten()) if isinstance(whole, exp.And) else [whole]
        found |= {normal(p): p for p in parts if isinstance(p, exp.Expression)}
    return found


def normal(node: exp.Expression) -> str:
    return node.sql(dialect="bigquery", comments=False, normalize=True).lower()


def allowed(node: exp.Expression) -> tuple[str, frozenset[str]] | None:
    """The column a condition is about and the fixed values it lets through."""
    if (
        isinstance(node, exp.EQ)
        and isinstance(node.this, exp.Column)
        and isinstance(node.expression, exp.Literal)
    ):
        return normal(node.this), frozenset({normal(node.expression)})
    if isinstance(node, exp.In) and isinstance(node.this, exp.Column):
        values = node.expressions
        if values and all(isinstance(e, exp.Literal) for e in values):
            return normal(node.this), frozenset(normal(e) for e in values)
    return None


def bound(node: exp.Expression) -> tuple[str, bool, str] | None:
    """The column, whether the limit is a lower one, and the fixed limit."""
    lower = isinstance(node, exp.GT | exp.GTE)
    if not lower and not isinstance(node, exp.LT | exp.LTE):
        return None
    if isinstance(node.expression, exp.Literal):
        return normal(node.this), lower, str(node.expression.this)
    return None


def larger(a: str, b: str) -> bool:
    try:
        return float(a) > float(b)
    except ValueError:
        return a > b


def same_subject(old: exp.Expression, new: exp.Expression) -> Direction | None:
    was, now = allowed(old), allowed(new)
    if was and now and was[0] == now[0]:
        return "down" if now[1] < was[1] else "up" if was[1] < now[1] else None
    low, high = bound(old), bound(new)
    if low and high and low[:2] == high[:2] and low[2] != high[2]:
        return "down" if larger(high[2], low[2]) is low[1] else "up"
    return None


def about(node: exp.Expression) -> set[str]:
    return {c.name.lower() for c in node.find_all(exp.Column)}


def filters(old: exp.Expression, new: exp.Expression) -> list[Effect]:
    before, after = conjuncts(old), conjuncts(new)
    gone = [before[k] for k in before if k not in after]
    added = [after[k] for k in after if k not in before]
    found: list[Effect] = []
    for lost in list(gone):
        for gained in list(added):
            if direction := same_subject(lost, gained):
                found.append(
                    Effect(
                        direction,
                        f"its filter went from `{lost.sql('bigquery')}` to `{gained.sql('bigquery')}`",
                    )
                )
                gone.remove(lost)
                added.remove(gained)
                break
    unclear = {w for n in gone for w in about(n)} & {w for n in added for w in about(n)}
    found += [
        Effect("down", f"it gained the filter `{n.sql('bigquery')}`") for n in added if not about(n) & unclear
    ]
    found += [
        Effect("up", f"it lost the filter `{n.sql('bigquery')}`") for n in gone if not about(n) & unclear
    ]
    return found


def side(join: exp.Join) -> str:
    kept = str(join.side or "").upper()
    return kept if kept in {"LEFT", "RIGHT", "FULL"} else "CROSS" if join.kind == "CROSS" else "INNER"


def joins(old: exp.Expression, new: exp.Expression) -> list[Effect]:
    def every(tree: exp.Expression) -> dict[str, exp.Join]:
        return {normal(j.this): j for j in tree.find_all(exp.Join) if isinstance(j.this, exp.Expression)}

    before, after = every(old), every(new)
    found: list[Effect] = []
    for name in before.keys() & after.keys():
        was, now = side(before[name]), side(after[name])
        if was == now:
            continue
        label = f"its join to `{name}` went from {was.lower()} to {now.lower()}"
        if now == "INNER":
            found.append(Effect("down", label))
        elif was == "INNER":
            found.append(Effect("up", label))
    found += [
        Effect("down", f"it gained an inner join to `{n}`")
        for n in after.keys() - before.keys()
        if side(after[n]) == "INNER"
    ]
    return found


def shape(old: exp.Expression, new: exp.Expression) -> list[Effect]:
    found: list[Effect] = []

    def count(tree: exp.Expression, kind: type[exp.Expression]) -> int:
        return len(list(tree.find_all(kind)))

    for kind, name in ((exp.Distinct, "distinct"), (exp.Limit, "limit")):
        if count(new, kind) > count(old, kind):
            found.append(Effect("down", f"it gained a {name}"))
        elif count(new, kind) < count(old, kind):
            found.append(Effect("up", f"it lost its {name}"))
    if (was := count(old, exp.Union)) != (now := count(new, exp.Union)):
        found.append(
            Effect("down", "it reads one source fewer")
            if now < was
            else Effect("up", "it reads one source more")
        )
    return found


def replaces(tree: exp.Expression) -> bool | None:
    if isinstance(tree, exp.Insert):
        return bool(tree.args.get("overwrite"))
    return True if isinstance(tree, exp.Create | exp.Merge) else None


def writing(old: exp.Expression, new: exp.Expression) -> list[Effect]:
    if replaces(old) is True and replaces(new) is False:
        return [Effect("up", "it now adds its rows to the table instead of replacing them")]
    if replaces(old) is False and replaces(new) is True:
        return [Effect("down", "it now replaces the table instead of adding to it")]
    return []


def nulls(old: exp.Expression, new: exp.Expression) -> list[str]:
    """Edits that let more nulls through."""
    found = [e.what for e in joins(old, new) if e.direction == "up"]
    fixed = {normal(c) for c in old.find_all(exp.Coalesce)} - {normal(c) for c in new.find_all(exp.Coalesce)}
    return found + [f"it no longer replaces nulls with `{c}`" for c in sorted(fixed)]


def effects(before: str, after: str) -> list[Effect] | None:
    """None when either version cannot be read; otherwise each edit that moves the number of rows."""
    old, new = parsed(before), parsed(after)
    if old is None or new is None:
        return None
    return [*filters(old, new), *joins(old, new), *shape(old, new), *writing(old, new)]


def null_effects(before: str, after: str) -> list[str] | None:
    old, new = parsed(before), parsed(after)
    return None if old is None or new is None else nulls(old, new)
