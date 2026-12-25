import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Literal

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import Scope, ScopeType, traverse_scope
from sqlglot.tokenizer_core import TokenType

DIALECT = "bigquery"
PLAIN = re.compile(r"[A-Za-z_]\w*")
TEMPLATE = re.compile(r"\{\{(?P<value>.*?)\}\}|\$\{(?P<dataform>.*?)\}|\{%.*?%\}|\{#.*?#\}", re.S)
REFERENCE = re.compile(r"^\W*(?:ref|source)\s*\(\s*(['\"][^)]*)\)\W*$")
Origin = Literal["input", "defined", "absent", "unknown"]


class Unsafe(Exception):
    """Why no edit can be shown to be safe, in words for the reviewer."""


SQL = (".sql", ".sqlx", ".ddl")


@dataclass(frozen=True)
class Edit:
    start: int
    end: int
    text: str


@dataclass(frozen=True)
class Rewrite:
    lines: list[str] = field(default_factory=list)
    before: str = ""
    after: str = ""
    output: str = ""
    changed: tuple[int, ...] = ()


@dataclass(frozen=True)
class Source:
    lines: list[str]
    first: int = 1
    total: int | None = None

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    @property
    def starts(self) -> bool:
        return self.first == 1

    @property
    def ends(self) -> bool:
        return self.total is None or self.first + len(self.lines) - 1 >= self.total


def quote(name: str, like: exp.Identifier) -> str:
    return f"`{name}`" if like.args.get("quoted") or not PLAIN.fullmatch(name) else name


def same(one: object, other: object) -> bool:
    return str(one or "").lower() == str(other or "").lower() != ""


def same_table(parts: list[str], name: str) -> bool:
    a, b = [p.lower() for p in parts], [p.lower() for p in name.replace("`", "").split(".")]
    size = min(len(a), len(b))
    return size > 0 and a[-size:] == b[-size:]


def without_templates(text: str) -> tuple[str, dict[str, str]]:
    stands_for: dict[str, str] = {}

    def blank(part: str) -> str:
        return re.sub(r"[^\n]", " ", part)

    def plain(match: re.Match[str]) -> str:
        whole, inner = match[0], match["value"] or match["dataform"] or ""
        name = f"t{len(stands_for)}_"
        if not inner.strip() or "\n" in whole or inner.strip().startswith("config") or len(name) > len(whole):
            return blank(whole)
        name = name.ljust(len(whole), "_")
        named = REFERENCE.match(inner)
        parts = [p.strip(" '\"") for p in named[1].split(",")] if named else []
        stands_for[name] = ".".join(parts)
        return name

    return TEMPLATE.sub(plain, text), stands_for


def statement_span(source: Source, plain: str, line: int) -> tuple[int, int]:
    offsets = [0]
    for text in source.lines:
        offsets.append(offsets[-1] + len(text) + 1)
    low, high = offsets[line - source.first], offsets[line - source.first + 1] - 1
    try:
        tokens = sqlglot.tokenize(plain, read=DIALECT)
    except sqlglot.errors.SqlglotError as error:
        raise Unsafe("the query around this line could not be read as SQL") from error
    breaks = [t.start for t in tokens if t.token_type is TokenType.SEMICOLON]
    within = [b for b in breaks if low <= b < high and plain[b + 1 : high].strip()]
    if within:
        raise Unsafe("more than one statement stands on this line")
    start = max((b + 1 for b in breaks if b < low), default=0)
    end = min((b for b in breaks if b >= low), default=len(plain))
    if (start == 0 and not source.starts) or (end == len(plain) and not source.ends):
        raise Unsafe("only a part of the file was read, and the query around this line is not complete in it")
    return start, end


def parse(plain: str, span: tuple[int, int]) -> exp.Expr:
    start, end = span
    text = re.sub(r"[^\n]", " ", plain[:start]) + plain[start:end]
    try:
        tree = sqlglot.parse_one(text, read=DIALECT)
    except (sqlglot.errors.SqlglotError, RecursionError) as error:
        raise Unsafe("the query around this line could not be read as SQL") from error
    if tree is None or isinstance(tree, exp.Command):
        raise Unsafe("the query around this line could not be read as SQL")
    return tree


def span_of(name: exp.Expr) -> tuple[int, int]:
    if "start" not in name.meta or "end" not in name.meta:
        raise Unsafe("the place of a name in the query could not be found")
    return int(name.meta["start"]), int(name.meta["end"]) + 1


def names_in(tree: exp.Expr) -> list[list[str]]:
    return [[p.alias_or_name for p in select.expressions] for select in tree.find_all(exp.Select)]


def outer(scope: Scope) -> Scope | None:
    sees = scope.scope_type in {ScopeType.SUBQUERY, ScopeType.SET_OPERATION}
    return scope.parent if sees else None


class Reader:
    def __init__(
        self,
        tree: exp.Expr,
        table: str,
        column: str,
        columns_of: Mapping[str, set[str]],
        stands_for: Mapping[str, str],
    ) -> None:
        self.tree, self.table, self.column = tree, table, column
        self.columns_of, self.stands_for = columns_of, stands_for
        self.scopes = {id(s.expression): s for s in traverse_scope(tree)}

    def line_of(self, node: exp.Expr) -> int:
        return int(next((n.meta["line"] for n in node.find_all(exp.Identifier) if "line" in n.meta), 0))

    def parts_of(self, table: exp.Table) -> list[str]:
        parts = [p.name for p in table.parts]
        if len(parts) == 1 and parts[0] in self.stands_for:
            return self.stands_for[parts[0]].split(".")
        return [q for p in parts for q in p.split(".")]

    def provides(self, source: exp.Expr | Scope, depth: int = 0) -> Origin:
        if depth > 40:
            return "unknown"
        if isinstance(source, exp.Table):
            parts = self.parts_of(source)
            if same_table(parts, self.table):
                return "input"
            known = next((c for name, c in self.columns_of.items() if same_table(parts, name)), None)
            return "unknown" if known is None else "defined" if self.column.lower() in known else "absent"
        if not isinstance(source, Scope):
            return "unknown"
        if isinstance(source.expression, exp.SetOperation):
            found = {self.provides(s, depth + 1) for s in source.set_operation_scopes}
            return found.pop() if len(found) == 1 else "unknown"
        if not isinstance(source.expression, exp.Select):
            return "unknown"
        found = set()
        for projection in source.expression.expressions:
            star = projection.this if isinstance(projection, exp.Column) else projection
            if not isinstance(star, exp.Star):
                if same(projection.alias_or_name, self.column):
                    return "defined"
                continue
            if any(same(e.alias_or_name, self.column) for e in star.args.get("replace") or []):
                return "defined"
            if any(same(e.name, self.column) for e in star.args.get("except_") or []):
                continue
            wanted = projection.table if isinstance(projection, exp.Column) else None
            for alias, (_, inner) in source.selected_sources.items():
                if not wanted or same(alias, wanted):
                    found.add(self.provides(inner, depth + 1))
        found.discard("absent")
        return found.pop() if len(found) == 1 else "unknown" if found else "absent"

    def origin(self, scope: Scope | None, qualifier: str | None) -> Origin:
        while scope is not None:
            inputs = {alias: source for alias, (_, source) in scope.selected_sources.items()}
            if qualifier:
                named = next((s for alias, s in inputs.items() if same(alias, qualifier)), None)
                if named is not None:
                    found = self.provides(named)

                    return "defined" if found == "unknown" and isinstance(named, exp.Table) else found
            elif inputs:
                owners = {self.provides(s) for s in inputs.values()} - {"absent"}
                if owners:
                    return owners.pop() if len(owners) == 1 else "unknown"
            scope = outer(scope)
        return "unknown" if qualifier is None else "absent"

    def uses(self) -> Iterator[tuple[exp.Column, exp.Identifier, bool]]:
        for column in self.tree.find_all(exp.Column):
            parts = [p for p in column.parts if isinstance(p, exp.Identifier)]
            holder = column.find_ancestor(exp.Select, exp.SetOperation)
            if not isinstance(holder, exp.Select):
                continue
            scope = self.scopes.get(id(holder))
            for index, part in enumerate(parts):
                if not same(part.name, self.column):
                    continue
                if index == 0 and len(parts) > 1 and self.is_alias(scope, part.name):
                    continue
                qualifier = parts[index - 1].name if index else None
                path = [p.name for p in parts[:index]]
                through_table = index + 1 == len(parts) and same_table(path, self.table)
                if (index > 1 or (index == 1 and not self.is_alias(scope, qualifier))) and not through_table:
                    continue
                where = f"line {part.meta.get('line', '?')}"
                if isinstance(column.parent, exp.Star):
                    raise Unsafe(
                        f"{where} names {part.name} in a list of columns that a star leaves out or replaces"
                    )
                if index == 0 and self.is_output_name(column, holder):
                    continue
                origin = self.origin(scope, qualifier)
                if origin == "unknown":
                    raise Unsafe(
                        f"{where} uses {part.name} in a query with several sources, and the text does not say which input"
                        " it comes from"
                    )
                if origin == "input":
                    yield column, part, index == len(parts) - 1

    @staticmethod
    def is_alias(scope: Scope | None, name: str | None) -> bool:
        while scope is not None:
            if any(same(alias, name) for alias in scope.selected_sources):
                return True
            scope = outer(scope)
        return False

    def is_output_name(self, column: exp.Column, select: exp.Select) -> bool:
        clause = column.find_ancestor(exp.Group, exp.Order, exp.Having, exp.Qualify, exp.Select)
        if clause is None or isinstance(clause, exp.Select):
            return False
        named = [p for p in select.expressions if same(p.alias_or_name, self.column)]
        if not named:
            return False
        if column.parent is clause or (
            isinstance(column.parent, exp.Ordered) and column.parent.parent is clause
        ):
            return True
        plain = named[0].unalias()
        if isinstance(plain, exp.Column) and same(plain.name, self.column):
            return False
        raise Unsafe(
            f"line {column.this.meta.get('line', '?')} uses {column.name}, which can be the input field or the output"
            " column of the same name"
        )

    def output_open(self) -> bool:
        roots = [s for s in self.scopes.values() if s.parent is None and s.is_root]
        while roots:
            scope = roots.pop()
            if isinstance(scope.expression, exp.SetOperation):
                roots += scope.set_operation_scopes
                continue
            for projection in (
                scope.expression.expressions if isinstance(scope.expression, exp.Select) else []
            ):
                star = projection.this if isinstance(projection, exp.Column) else projection
                if not isinstance(star, exp.Star):
                    continue
                wanted = projection.table if isinstance(projection, exp.Column) else None
                for alias, (_, inner) in scope.selected_sources.items():
                    passed = self.provides(inner) if not wanted or same(alias, wanted) else "absent"

                    if passed == "input" or (passed == "unknown" and not isinstance(inner, exp.Table)):
                        return True
        return False


def checked(
    source: Source,
    plain: str,
    span: tuple[int, int],
    tree: exp.Expr,
    edits: list[Edit],
    expected: exp.Expr,
) -> tuple[str, str]:
    text = source.text
    after, plain_after = text, plain
    for edit in sorted(edits, key=lambda e: e.start, reverse=True):
        if text[edit.start : edit.end] != plain[edit.start : edit.end]:
            raise Unsafe("the name stands inside a template expression")
        after = after[: edit.start] + edit.text + after[edit.end :]
        plain_after = plain_after[: edit.start] + edit.text + plain_after[edit.end :]
    grown = len(plain_after) - len(plain)
    again = parse(plain_after, (span[0], span[1] + grown))
    if names_in(again) != names_in(tree):
        raise Unsafe("the edit would change the name or the order of an output column")
    if again.sql(DIALECT, comments=False) != expected.sql(DIALECT, comments=False):
        raise Unsafe("the edit would change another expression of the query")
    return after, plain_after


def named_child(column: exp.Column) -> bool:
    return (isinstance(column.parent, exp.Select) and column.arg_key == "expressions") or (
        isinstance(column.parent, exp.Struct) and column.arg_key == "expressions"
    )


def alias_end(column: exp.Column) -> tuple[int, str] | None:
    parent = column.parent
    if not isinstance(parent, exp.Alias) or not isinstance(alias := parent.args.get("alias"), exp.Identifier):
        return None
    return span_of(alias)[1], alias.name


def open_source(source: Source, line: int) -> tuple[str, dict[str, str], tuple[int, int], exp.Expr]:
    if not source.first <= line < source.first + len(source.lines):
        raise Unsafe("the failing line was not read")
    plain, stands_for = without_templates(source.text)
    span = statement_span(source, plain, line)
    return plain, stands_for, span, parse(plain, span)


def rename_column(
    source: Source,
    line: int,
    table: str,
    old: str,
    new: str,
    columns_of: Mapping[str, set[str]] | None = None,
) -> Rewrite:
    plain, stands_for, span, tree = open_source(source, line)
    reader = Reader(tree, table, old, columns_of or {}, stands_for)
    if any(same(i.name, old) for j in tree.find_all(exp.Join) for i in j.args.get("using") or []):
        raise Unsafe(f"the query joins with USING ({old}), which needs the same name on both sides")
    if tree.find(exp.Pivot):
        raise Unsafe("the query pivots its input, so its output columns depend on more than this name")
    if reader.output_open():
        raise Unsafe(
            f"the query returns every column of {table} through a star, so its output columns follow the input and an edit of"
            " one name cannot keep them"
        )
    edits: list[Edit] = []
    lines: set[int] = set()
    shown: tuple[str, str, str] | None = None
    text = source.text

    expected = parse(plain, span)
    twins = {span_of(i)[0]: i for i in expected.find_all(exp.Identifier) if "start" in i.meta}
    for column, part, last in reader.uses():
        start, end = span_of(part)
        written = text[start:end]
        fresh = quote(new, part)
        aliased = last and named_child(column)
        edits.append(Edit(start, end, f"{fresh} AS {written}" if aliased else fresh))
        number = source.first + text.count("\n", 0, start)
        lines.add(number)
        twin = twins[start]
        whole = twin.find_ancestor(exp.Column)
        twin.set("this", new)
        twin.set("quoted", fresh.startswith("`"))
        if aliased and whole is not None:
            name = exp.to_identifier(part.name, quoted=bool(part.args.get("quoted")))
            if isinstance(whole.parent, exp.Struct):
                whole.replace(exp.PropertyEQ(this=name, expression=whole.copy()))
            else:
                whole.replace(exp.Alias(this=whole.copy(), alias=name))
        if number == line and shown is None:
            begin = min(span_of(p)[0] for p in column.parts if isinstance(p, exp.Identifier))
            tail = alias_end(column) if last else None
            stop = tail[0] if tail else end
            kept = part.name if aliased else tail[1] if tail else ""
            result = text[begin:start] + edits[-1].text + text[end:stop]
            shown = text[begin:stop], result, kept
    if shown is None:
        raise Unsafe(f"line {line} does not read {old} from {table} itself")
    after, _ = checked(source, plain, span, tree, edits, expected)
    before, result, kept = shown
    output = f"the output name {kept} stays" if kept else "the output columns stay as they are"
    return Rewrite(after.split("\n"), before, result, output, tuple(sorted(lines)))


def qualify_column(
    source: Source,
    line: int,
    table: str,
    name: str,
    columns_of: Mapping[str, set[str]] | None = None,
) -> Rewrite:
    """Say which input a name comes from, when a second input has gained the same name."""
    plain, stands_for, span, tree = open_source(source, line)
    reader = Reader(tree, table, name, columns_of or {}, stands_for)
    expected, text = parse(plain, span), source.text
    twins = {span_of(i)[0]: i for i in expected.find_all(exp.Identifier) if "start" in i.meta}
    edits: list[Edit] = []
    lines: set[int] = set()
    shown: tuple[str, str] | None = None
    for column in tree.find_all(exp.Column):
        select = column.find_ancestor(exp.Select, exp.SetOperation)
        if not same(column.name, name) or column.table or not isinstance(select, exp.Select):
            continue
        scope = reader.scopes.get(id(select))
        if scope is None or reader.is_output_name(column, select):
            continue
        owners = [a for a, (_, s) in scope.selected_sources.items() if reader.provides(s) == "input"]
        if len(owners) != 1:
            raise Unsafe(f"the query reads {table} {len(owners) or 'no'} times where it uses {name}")
        start, end = span_of(column.this)
        prefix = quote(owners[0], exp.to_identifier(owners[0]))
        edits.append(Edit(start, end, f"{prefix}.{text[start:end]}"))
        number = source.first + text.count("\n", 0, start)
        lines.add(number)
        twin = twins[start].find_ancestor(exp.Column)
        if twin is None:
            raise Unsafe("the place of a name in the query could not be found")
        twin.set("table", exp.to_identifier(owners[0], quoted=prefix.startswith("`")))
        if number == line and shown is None:
            shown = text[start:end], edits[-1].text
    if shown is None:
        raise Unsafe(f"line {line} does not use {name} without saying which input it comes from")
    after, _ = checked(source, plain, span, tree, edits, expected)
    kept = f"the output name {name} stays"
    return Rewrite(after.split("\n"), *shown, kept, tuple(sorted(lines)))


def leave_out_columns(source: Source, line: int, table: str, names: list[str]) -> Rewrite:
    """Keep a query that selects every column to the columns it had before its input gained some."""
    plain, stands_for, span, tree = open_source(source, line)
    text, reader = source.text, Reader(tree, table, names[0], {}, stands_for)
    stars = [
        p
        for select in tree.find_all(exp.Select)
        for p in select.expressions
        if isinstance(p.this if isinstance(p, exp.Column) else p, exp.Star)
    ]
    if len(stars) != 1:
        raise Unsafe(f"the query selects every column in {len(stars)} places")
    [star], select = stars, stars[0].find_ancestor(exp.Select)
    scope = reader.scopes.get(id(select))
    if isinstance(star, exp.Column) or scope is None or star.args.get("except_") or star.args.get("replace"):
        raise Unsafe("the star of the query already leaves out or replaces columns, or belongs to one input")
    if [reader.provides(s) for _, s in scope.selected_sources.values()] != ["input"]:
        raise Unsafe(f"the star of the query does not take its columns from {table} alone")
    tokens = sqlglot.tokenize(plain, read=DIALECT)
    selects = [
        n for n, t in enumerate(tokens) if t.token_type is TokenType.SELECT and span[0] <= t.start < span[1]
    ]
    begins = [
        tokens[n].start
        for s in selects
        for n in (s + 1, s + 2)
        if n < len(tokens)
        and tokens[n].token_type is TokenType.STAR
        and (n == s + 1 or tokens[s + 1].token_type is TokenType.DISTINCT)
    ]
    if len(begins) != 1:
        raise Unsafe("the place of the star in the query could not be found")
    begin = begins[0]
    listed = ", ".join(quote(n, exp.to_identifier(n)) for n in names)
    after = f"{text[: begin + 1]} EXCEPT ({listed}){text[begin + 1 :]}"
    again = parse(
        f"{plain[: begin + 1]} EXCEPT ({listed}){plain[begin + 1 :]}", (span[0], span[1] + len(listed) + 10)
    )
    expected = parse(plain, span)
    twin = next(s for s in expected.find_all(exp.Star))
    twin.set("except_", [exp.to_identifier(n) for n in names])
    if again.sql(DIALECT, comments=False) != expected.sql(DIALECT, comments=False):
        raise Unsafe("the edit would change another expression of the query")
    number = source.first + text.count("\n", 0, begin)
    return Rewrite(
        after.split("\n"), "*", f"* EXCEPT ({listed})", "the output columns stay as they were", (number,)
    )


def cast_column(source: Source, line: int, name: str, to: str) -> Rewrite:
    plain, _, span, tree = open_source(source, line)
    text = source.text
    found = [
        c
        for c in tree.find_all(exp.Column)
        if same(c.name, name) and source.first + text.count("\n", 0, span_of(c.this)[0]) == line
    ]
    if len(found) != 1:
        raise Unsafe(f"line {line} uses {name} {len(found)} times")
    [column] = found
    if isinstance(column.parent, exp.Cast | exp.Star) or not isinstance(
        column.find_ancestor(exp.Select, exp.SetOperation), exp.Select
    ):
        raise Unsafe(f"line {line} already converts {name}, or does not read it as a value")
    begin = min(span_of(p)[0] for p in column.parts if isinstance(p, exp.Identifier))
    start, end = span_of(column.this)
    aliased = named_child(column)
    ending = f" AS {text[start:end]}" if aliased else ""
    changed = f"CAST({text[begin:end]} AS {to}){ending}"
    expected = parse(plain, span)
    twin = next(
        c for c in expected.find_all(exp.Column) if c.this.meta.get("start") == column.this.meta.get("start")
    )
    cast = exp.cast(twin.copy(), to, dialect=DIALECT)
    label = exp.to_identifier(column.name, quoted=bool(column.this.args.get("quoted")))
    if not aliased:
        twin.replace(cast)
    elif isinstance(column.parent, exp.Struct):
        twin.replace(exp.PropertyEQ(this=label, expression=cast))
    else:
        twin.replace(exp.Alias(this=cast, alias=label))
    after, _ = checked(source, plain, span, tree, [Edit(begin, end, changed)], expected)
    tail = alias_end(column)
    stop = tail[0] if tail else end
    kept = column.name if aliased else tail[1] if tail else ""
    output = f"the output name {kept} stays" if kept else "the output columns stay as they are"
    return Rewrite(after.split("\n"), text[begin:stop], changed + text[end:stop], output, (line,))


def guard_divisor(source: Source, line: int) -> Rewrite:
    plain, _, span, tree = open_source(source, line)
    text = source.text
    first = sum(len(t) + 1 for t in source.lines[: line - source.first])
    last = first + len(source.lines[line - source.first])
    tokens = sqlglot.tokenize(plain, read=DIALECT)
    slashes = [t for t in tokens if t.token_type is TokenType.SLASH and first <= t.start < last]
    if len(slashes) != 1:
        raise Unsafe(f"line {line} holds {len(slashes)} divisions")
    divisor = re.compile(r"\s*([A-Za-z_][\w.]*(?:\([^()]*\))?)").match(plain, slashes[0].end + 1)
    if divisor is None or divisor.end() > last:
        raise Unsafe(f"the divisor on line {line} is more than one name or call")
    start, end = divisor.span(1)
    inside = [i for i in tree.find_all(exp.Identifier) if start <= int(i.meta.get("start", -1)) < end]
    expected = parse(plain, span)
    divisions = [
        d
        for d in expected.find_all(exp.Div)
        if any(
            i.meta.get("start") == n.meta.get("start")
            for i in d.expression.find_all(exp.Identifier)
            for n in inside
        )
        and not d.expression.find(exp.Div)
    ]
    if len(divisions) != 1 or divisions[0].expression.find(exp.Nullif) or not inside:
        raise Unsafe(f"the divisor on line {line} could not be found in the query")
    right = divisions[0].expression
    right.replace(exp.Nullif(this=right.copy(), expression=exp.Literal.number(0)))
    after, _ = checked(
        source, plain, span, tree, [Edit(start, end, f"NULLIF({text[start:end]}, 0)")], expected
    )
    return Rewrite(
        after.split("\n"),
        text[start:end],
        f"NULLIF({text[start:end]}, 0)",
        "the output columns stay as they are",
        (line,),
    )
