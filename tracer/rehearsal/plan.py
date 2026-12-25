"""Turns a query and the table schemas on record into small worlds that the engine can run.

Every table is built from the columns on record and filled with made-up rows. The rows are worked out from the
column names and types alone, so the same query always meets the same rows, and a field that was renamed or changed
type holds the same values on both sides of the change.
"""

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import Scope, traverse_scope
from sqlglot.tokenizer_core import TokenType

from tracer.worker.analysis.rewrite import DIALECT, same, same_table, without_templates

ROWS = 8
MOST_COLUMNS = 200
NUMBERS = {"INT", "NUMERIC", "FLOAT"}
PARAMETER = "batch-1"
TODAY = "2024-01-31"  # rows are dated in the weeks before it
INCREMENTAL = re.compile(
    r"\{%-?\s*if\s+is_incremental\(\s*\)\s*-?%\}((?:(?!\{%).)*)\{%-?\s*endif\s*-?%\}", re.S
)
LOGIC = re.compile(r"\{%-?\s*(?:if|for|macro|call|include|import)\b")
HOLE = re.compile(r"\bt\d+_+")
SUMMED = (exp.Sum, exp.Avg, exp.Binary, exp.SafeDivide, exp.Round, exp.Abs, exp.Neg)
MADE_FROM = (exp.EQ, exp.NEQ, exp.In)


class Unready(Exception):
    """Why a query cannot be rehearsed, in words for the reviewer."""


class Unparsed(Exception):
    """The query is not valid SQL, which is itself an outcome of a rehearsal."""


@dataclass
class Table:
    parts: list[str]
    columns: dict[str, str] = field(default_factory=dict)
    recorded: bool = False


@dataclass(frozen=True)
class Statement:
    tree: exp.Expr
    holes: Mapping[str, str]
    text: str = ""


def family(kind: str) -> str:
    said = kind.strip().upper()
    if re.match(r"(?:BIG|SMALL|TINY|BYTE)?INT(?:EGER|\d+)?\b", said):
        return "INT"
    if re.match(r"(?:BIG)?(?:NUMERIC|DECIMAL)|NUMBER|MONEY", said):
        return "NUMERIC"
    if re.match(r"FLOAT|DOUBLE|REAL", said):
        return "FLOAT"
    if said.startswith("BOOL"):
        return "BOOL"
    if said.startswith(("TIMESTAMP", "DATETIME")):
        return "TIMESTAMP"
    if said == "DATE":
        return "DATE"
    if re.match(r"ARRAY|RECORD|STRUCT|REPEATED|JSON|GEOGRAPHY|BYTES|MAP|VARIANT|OBJECT", said):
        return "NESTED"
    return "STRING"


# Decimals run as doubles, because the engine and the warehouse differ in how far a decimal may grow.
ENGINE_TYPE = {
    "INT": "BIGINT",
    "NUMERIC": "DOUBLE",
    "FLOAT": "DOUBLE",
    "BOOL": "BOOLEAN",
    "TIMESTAMP": "TIMESTAMP",
    "DATE": "DATE",
    "STRING": "VARCHAR",
}


def full_refresh(text: str) -> str:
    """The query as it runs when its table is built from nothing. Other template logic cannot be followed."""
    left = INCREMENTAL.sub(lambda m: re.sub(r"[^\n]", " ", m[0]), text)
    if LOGIC.search(left):
        raise Unready("template logic that was not expanded decides what the query says")
    return left


def statements(text: str) -> tuple[list[str], dict[str, str]]:
    """The statements of a file, with templates replaced by names of the same length."""
    plain, holes = without_templates(full_refresh(text))
    try:
        tokens = sqlglot.tokenize(plain, read=DIALECT)
    except sqlglot.errors.SqlglotError as error:
        raise Unparsed(str(error)) from error
    breaks = [t.start for t in tokens if t.token_type is TokenType.SEMICOLON]
    found, start = [], 0
    for end in [*breaks, len(plain)]:
        if any(start <= t.start < end and t.token_type is not TokenType.SEMICOLON for t in tokens):
            found.append(re.sub(r"[^\n]", " ", plain[:start]) + plain[start:end])
        start = end + 1
    return found, holes


def read_statement(text: str, line: int | None) -> Statement:
    parts, holes = statements(text)
    if not parts:
        raise Unready("the file holds no statement")
    chosen = parts[0]
    if len(parts) > 1:
        if line is None:
            raise Unready("the file holds several statements, and nothing says which one failed")
        reached = [p for p in parts if len(p) - len(p.lstrip()) <= offset_of(text, line)]
        chosen = reached[-1] if reached else parts[0]
    try:
        tree = sqlglot.parse_one(chosen, read=DIALECT)
    except (sqlglot.errors.SqlglotError, RecursionError) as error:
        raise Unparsed(re.sub(r"\x1b\[\d*m", "", str(error)).split("\n", 1)[0]) from error
    target = tree.this if isinstance(tree, exp.Insert) else None
    if isinstance(tree, exp.Create | exp.Insert):
        tree = tree.expression
    if isinstance(tree, exp.Subquery):
        tree = tree.unnest()
    if isinstance(target, exp.Schema) and target.expressions and isinstance(tree, exp.Query):
        # An insert names its columns by position, so the names inside the query are not its output.
        names = [exp.to_identifier(c.name) for c in target.expressions]
        written_as = exp.TableAlias(this=exp.to_identifier("written"), columns=names)
        tree = exp.select("*").from_(exp.Subquery(this=tree, alias=written_as))
    if not isinstance(tree, exp.Select | exp.SetOperation):
        raise Unready("only a query that selects rows can be rehearsed")
    return Statement(tree, holes, chosen.strip())


def offset_of(text: str, line: int) -> int:
    return sum(len(t) + 1 for t in text.split("\n")[:line]) - 1


def parts_of(table: exp.Table, holes: Mapping[str, str]) -> list[str]:
    if not isinstance(table.this, exp.Identifier):
        raise Unready("the query reads from a function, not from a table")
    parts = [p.name for p in table.parts]
    if len(parts) == 1 and parts[0] in holes:
        if not holes[parts[0]]:
            raise Unready("a template that was not expanded decides which table is read")
        return holes[parts[0]].split(".")
    if any(HOLE.fullmatch(p) and p in holes for p in parts):
        raise Unready("a template that was not expanded decides which table is read")
    return [q for p in parts for q in p.split(".")]


class World:
    """The tables that one query reads, as the records describe them."""

    def __init__(
        self,
        statement: Statement,
        schemas: Mapping[str, Mapping[str, str]],
        gone: Mapping[str, str | None],
        guesses: dict[str, str] | None = None,
        may_assume: bool = True,
    ):
        self.tree, self.holes, self.gone = (
            statement.tree,
            statement.holes,
            {g.lower(): t for g, t in gone.items()},
        )
        self.guesses = guesses if guesses is not None else {}
        self.may_assume = may_assume
        self.scopes = {id(s.expression): s for s in traverse_scope(self.tree)}
        self.tables: dict[tuple[str, ...], Table] = {}
        self.assumed: list[str] = []
        self.asked: dict[str, list[str]] = {}
        self.avoided: dict[str, list[str]] = {}
        if self.tree.find(exp.Pivot, exp.Unnest, exp.Lateral, exp.MatchRecognize):
            raise Unready("the query pivots or unnests its input")
        if self.tree.find(exp.Dot):
            raise Unready("the query reads nested fields")
        for scope in self.scopes.values():
            for source in scope.sources.values():
                if isinstance(source, exp.Table):
                    self.table_of(source, schemas)
        if not self.tables:
            raise Unready("the query reads no table")
        self.assume_columns()

    def table_of(self, source: exp.Table, schemas: Mapping[str, Mapping[str, str]] | None = None) -> Table:
        parts = parts_of(source, self.holes)
        key = tuple(p.lower() for p in parts)
        if key not in self.tables:
            named = next((c for name, c in (schemas or {}).items() if same_table(parts, name)), None)
            columns = {k.lower(): family(v) for k, v in (named or {}).items()}
            self.tables[key] = Table(parts, columns, named is not None)
        return self.tables[key]

    # Which table a column comes from, when the records do not list it

    def holders(self, source: Any, name: str, depth: int = 0) -> tuple[bool, list[Table]]:
        """Whether this source surely has the column, and otherwise the tables it could come from."""
        if isinstance(source, exp.Table):
            table = self.table_of(source)
            return name in table.columns, [table]
        if not isinstance(source, Scope) or depth > 40:
            return False, []
        if isinstance(source.expression, exp.SetOperation):
            inner = [self.holders(s, name, depth + 1) for s in source.set_operation_scopes]
            return any(sure for sure, _ in inner), [t for _, found in inner for t in found]
        open_: list[Table] = []
        for projection in getattr(source.expression, "expressions", []):
            star = projection.this if isinstance(projection, exp.Column) else projection
            if not isinstance(star, exp.Star):
                if same(projection.alias_or_name, name):
                    return True, []
                continue
            wanted = projection.table if isinstance(projection, exp.Column) else None
            for alias, (_, inside) in source.selected_sources.items():
                if not wanted or same(alias, wanted):
                    sure, found = self.holders(inside, name, depth + 1)
                    if sure:
                        return True, found
                    open_ += found
        return False, open_

    def assume_columns(self) -> None:
        for column in list(self.tree.find_all(exp.Column)):
            if isinstance(column.this, exp.Star) or column.args.get("db"):
                if column.args.get("db"):
                    raise Unready("the query reads nested fields")
                continue
            name = column.name.lower()
            if name in self.holes:
                column.replace(exp.Literal.string(PARAMETER))
                continue
            scope = self.scope_of(column)
            if scope is None:
                continue
            open_ = self.unlisted(scope, column, name)
            if open_ is None:
                continue
            tables = list({id(t): t for t in open_}.values())
            if name in self.gone:
                lost = self.gone[name]
                tables = [t for t in tables if lost and not same_table(t.parts, lost) and not t.recorded]
                if not tables or column.table == "" and len(open_) > 1:
                    continue  # the failure is that this name is missing, so it must stay missing
            if len(tables) > 1:
                tables = [t for t in tables if not t.recorded] or tables
            if not self.may_assume and name not in self.guesses and any(t.recorded for t in tables):
                continue  # only the edit names it, and neither the records nor the earlier query know it
            if len(tables) != 1:
                raise Unready(f"no record says which input {column.name} comes from")
            tables[0].columns[name] = self.guesses.setdefault(name, self.guess(column))
            self.assumed.append(name)

    def scope_of(self, node: exp.Expr) -> Scope | None:
        holder = node.find_ancestor(exp.Select)
        return self.scopes.get(id(holder)) if holder is not None else None

    def unlisted(self, scope: Scope | None, column: exp.Column, name: str) -> list[Table] | None:
        """The tables an unlisted column could belong to, or None when the query or the records explain it."""
        clause = column.find_ancestor(exp.Group, exp.Order, exp.Having, exp.Qualify, exp.Select)
        select = column.find_ancestor(exp.Select)
        outputs = select.expressions if select is not None else []
        by_output = not isinstance(clause, exp.Select) and not column.table
        if by_output and any(isinstance(p, exp.Alias) and same(p.alias, name) for p in outputs):
            return None
        seen: list[Table] = []
        while scope is not None:
            for alias, (_, source) in scope.selected_sources.items():
                if column.table and not same(alias, column.table):
                    continue
                sure, found = self.holders(source, name)
                if sure:
                    return None
                seen += found
            if seen or (column.table and any(same(a, column.table) for a in scope.selected_sources)):
                break
            scope = scope.parent
        return seen

    def guess(self, column: exp.Column) -> str:
        parent = column.parent
        if isinstance(parent, exp.Paren):
            parent = parent.parent
        if isinstance(parent, exp.EQ | exp.NEQ | exp.In | exp.GT | exp.GTE | exp.LT | exp.LTE | exp.Between):
            numbers = [e for e in parent.iter_expressions() if isinstance(e, exp.Literal) and not e.is_string]
            return "NUMERIC" if numbers else "STRING"
        if isinstance(parent, exp.Binary) and not isinstance(parent, exp.Connector | exp.DPipe | exp.Like):
            return "NUMERIC"
        return "NUMERIC" if isinstance(parent, SUMMED) and not isinstance(parent, exp.Binary) else "STRING"

    # The query and the rows

    def constants(self) -> None:
        """Give each column the values its filters ask for, so that rows get through them."""
        for node in self.tree.find_all(exp.Parameter, exp.Placeholder):
            node.replace(exp.Literal.string(PARAMETER))
        for literal in list(self.tree.find_all(exp.Literal)):
            if literal.is_string and any(h in str(literal.this) for h in self.holes):
                literal.replace(exp.Literal.string(PARAMETER))
        for test in self.tree.find_all(*MADE_FROM):
            column = test.this
            others = test.expressions if isinstance(test, exp.In) else [test.expression]
            if not isinstance(column, exp.Column) and len(others) == 1:
                column, others = others[0], [column]
            if not isinstance(column, exp.Column):
                continue
            kind = self.kind_of(column.name.lower())
            for other in others:
                if not isinstance(other, exp.Literal):
                    continue
                if other.this == PARAMETER and kind not in {"STRING", None}:
                    other.replace(exp.convert(cell(kind, column.name, 0, False)))
                    continue
                unwanted = isinstance(test, exp.NEQ) or isinstance(test.parent, exp.Not)
                store = self.avoided if unwanted else self.asked
                store.setdefault(column.name.lower(), []).append(str(other.this))

    def kind_of(self, name: str) -> str | None:
        return next((t.columns[name] for t in self.tables.values() if name in t.columns), None)

    def joined(self) -> set[str]:
        found: set[str] = set()
        for join in self.tree.find_all(exp.Join):
            found |= {i.name.lower() for i in join.args.get("using") or []}
        for test in self.tree.find_all(exp.EQ):
            if isinstance(test.this, exp.Column) and isinstance(test.expression, exp.Column):
                found |= {test.this.name.lower(), test.expression.name.lower()}
        return found

    def grouped(self) -> set[str]:
        """Columns whose values have to repeat, so that a group holds more than one row."""
        keys: list[exp.Expr] = []
        for window in self.tree.find_all(exp.Window):
            keys += window.args.get("partition_by") or []
        for select in self.tree.find_all(exp.Select):
            group = select.args.get("group")
            for key in group.expressions if group else []:
                position = int(key.this) if isinstance(key, exp.Literal) and str(key.this).isdigit() else 0
                keys += select.expressions[position - 1 : position] if position else [key]
        return {c.name.lower() for k in keys for c in k.find_all(exp.Column)}

    def query(self) -> str:
        """The query in the engine's dialect, reading the made-up tables. Division by zero stays an error."""
        names = {key: f"input_{n}" for n, key in enumerate(self.tables, 1)}
        for scope in self.scopes.values():
            for alias, source in list(scope.sources.items()):
                if isinstance(source, exp.Table) and isinstance(source.this, exp.Identifier):
                    if source.name in names.values():
                        continue
                    key = tuple(p.lower() for p in parts_of(source, self.holes))
                    source.set("db", None)
                    source.set("catalog", None)
                    source.set("this", exp.to_identifier(names[key]))
                    if not source.alias:
                        source.set("alias", exp.TableAlias(this=exp.to_identifier(alias)))
        for cast in self.tree.find_all(exp.DataType):
            if cast.this in {exp.DataType.Type.DECIMAL, exp.DataType.Type.BIGDECIMAL}:
                cast.replace(exp.DataType.build("double"))
        for division in list(self.tree.find_all(exp.Div)):
            below = division.expression
            failed = exp.func("error", exp.Literal.string("division by zero"))
            division.replace(
                exp.Case(
                    ifs=[
                        exp.If(this=exp.EQ(this=below.copy(), expression=exp.Literal.number(0)), true=failed)
                    ],
                    default=exp.Paren(this=division.copy()),
                )
            )
        for now in list(self.tree.find_all(exp.CurrentDate, exp.CurrentTimestamp, exp.CurrentDatetime)):
            kind = "date" if isinstance(now, exp.CurrentDate) else "timestamp"
            now.replace(exp.cast(exp.Literal.string(TODAY), kind))
        try:
            return self.tree.sql("duckdb", comments=False, unsupported_level=sqlglot.ErrorLevel.RAISE)
        except sqlglot.errors.UnsupportedError as error:
            raise Unready("the query uses something that the local engine does not have") from error


def salt(name: str) -> int:
    return int.from_bytes(hashlib.sha256(name.encode()).digest()[:2]) % 89 + 1


def cell(kind: str, name: str, row: int, shared: bool) -> Any:
    """One made-up value. Columns that join tables share their values; every other column has its own."""
    base = row + 1 if shared else (row + 1) * 7 + salt(name)
    if kind == "INT":
        return base
    if kind in {"NUMERIC", "FLOAT"}:
        return base + 0.25
    if kind == "BOOL":
        return row % 2 == 0
    if kind == "DATE":
        return f"2024-01-{base % 28 + 1:02d}"
    if kind == "TIMESTAMP":
        return f"2024-01-{base % 28 + 1:02d} {row:02d}:00:00"
    return f"{'key' if shared else name}-{row + 1}"


def written(value: Any, kind: str, to: str) -> Any:
    """The same value in the type the column has now."""
    if value is None or kind == to:
        return value
    if to == "STRING":
        return str(value)
    if to in NUMBERS and kind in NUMBERS:
        return int(value) if to == "INT" else float(value)
    return None


@dataclass(frozen=True)
class Alike:
    """Which column of the changed tables stands for which column before, and the type it had."""

    was: Mapping[str, str] = field(default_factory=dict)
    types: Mapping[str, str] = field(default_factory=dict)


def world(
    statement: Statement,
    schemas: Mapping[str, Mapping[str, str]],
    gone: Mapping[str, str | None],
    alike: Alike,
    zero: bool,
    guesses: dict[str, str],
    may_assume: bool = True,
) -> tuple[dict[str, Any], World]:
    found = World(statement, schemas, gone, guesses, may_assume)
    found.constants()
    shared = {alike.was.get(n, n) for n in found.joined()}
    repeated = {alike.was.get(n, n) for n in found.grouped()} - shared
    asked, avoided = ({alike.was.get(n, n): v for n, v in d.items()} for d in (found.asked, found.avoided))
    tables = []
    for number, table in enumerate(found.tables.values(), 1):
        columns = {n: k for n, k in table.columns.items() if k != "NESTED"}
        if not columns or len(columns) > MOST_COLUMNS:
            raise Unready(f"the columns of {'.'.join(table.parts)} are not known")
        rows = []
        for row in range(ROWS + zero):
            line = []
            for name, kind in columns.items():
                first = alike.was.get(name, name)
                made = alike.types.get(first, kind)
                value = cell(made, first, row % 3 if first in repeated else row, first in shared)
                wanted, unwanted = ([w for w in d.get(first, []) if fits(w, made)] for d in (asked, avoided))
                if (chosen := wanted) and row % 4 != 3:
                    value = chosen[row % len(chosen)]
                elif (chosen := unwanted) and row % 4 == 2:
                    value = chosen[row // 4 % len(chosen)]
                if row == ROWS and made in NUMBERS:
                    value = 0
                line.append(written(value, made, kind))
            rows.append(line)
        tables.append(
            {
                "name": f"input_{number}",
                "columns": [[n, ENGINE_TYPE[k]] for n, k in columns.items()],
                "rows": rows,
            }
        )
    return {"tables": tables, "query": found.query()}, found


def fits(literal: str, kind: str) -> bool:
    if kind in NUMBERS:
        return re.fullmatch(r"-?\d+(?:\.\d+)?", literal) is not None
    if kind in {"DATE", "TIMESTAMP"}:
        return re.match(r"\d{4}-\d\d-\d\d", literal) is not None
    return kind == "STRING"
