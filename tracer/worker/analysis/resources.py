import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

Kind = Literal["project", "dataset", "table"]
PATH = re.compile(r"(?i)^projects/([^/]+)(?:/datasets/([^/]+)(?:/tables/([^/]+))?)?$")
PREFIX = re.compile(r"(?i)^(?:bq|bigquery)://")
SCOPE_WORDS: dict[str, Kind] = {
    "project": "project",
    "projects": "project",
    "dataset": "dataset",
    "datasets": "dataset",
    "schema": "dataset",
    "table": "table",
    "tables": "table",
    "view": "table",
}


@dataclass(frozen=True)
class Ref:
    project: str | None
    dataset: str | None
    table: str | None
    raw: str

    @property
    def kind(self) -> Kind:
        return "table" if self.table else "dataset" if self.dataset else "project"

    @property
    def qualified(self) -> bool:
        return self.project is not None and (self.kind == "project" or self.dataset is not None)

    def text(self) -> str:
        head = f"{self.project}:" if self.project else ""
        return (
            head + ".".join(p for p in (self.dataset, self.table) if p)
            if self.dataset
            else self.project or ""
        )

    def covers(self, other: "Ref") -> bool:
        pairs = ((self.project, other.project), (self.dataset, other.dataset), (self.table, other.table))
        return all(mine is None or mine == theirs for mine, theirs in pairs) and self.kind != other.kind


def clean(text: str) -> str:
    return PREFIX.sub("", text.strip().strip("`'\"[]")).strip().lower()


def parse(text: str | None, scope: str | None = None) -> Ref | None:
    if not text or not (value := clean(text)):
        return None
    kind = SCOPE_WORDS.get((scope or "").strip().lower())
    if match := PATH.match(value):
        return Ref(match.group(1), match.group(2), match.group(3), text)
    if ":" in value:
        project, rest = value.split(":", 1)
        parts = [p for p in rest.split(".") if p]
        if len(parts) == 1:
            return (
                Ref(project, parts[0], None, text) if kind != "table" else Ref(project, None, parts[0], text)
            )
        return Ref(project, parts[0], ".".join(parts[1:]), text)
    parts = [p for p in value.split(".") if p]
    if len(parts) >= 3:
        return Ref(parts[0], parts[1], ".".join(parts[2:]), text)
    if len(parts) == 2:
        if kind == "dataset":
            return Ref(parts[0], parts[1], None, text)
        return Ref(None, parts[0], parts[1], text)
    if kind == "project":
        return Ref(parts[0], None, None, text)
    if kind == "dataset":
        return Ref(None, parts[0], None, text)
    return Ref(None, None, parts[0], text)


def known(refs: Iterable[Ref]) -> list[Ref]:
    return list({r.text(): r for r in refs if r.qualified and r.kind == "table"}.values())


def resolve(ref: Ref, context: Iterable[Ref]) -> tuple[Ref | None, str]:
    if ref.qualified:
        return ref, ""
    fits = [
        c
        for c in known(context)
        if all(
            mine is None or mine == theirs
            for mine, theirs in ((ref.project, c.project), (ref.dataset, c.dataset), (ref.table, c.table))
        )
    ]
    if len(fits) == 1:
        return fits[
            0
        ], f"{ref.raw} resolves to {fits[0].text()}, the only resource of that name in the records"
    if not fits:
        return None, f"{ref.raw} is not qualified and no record names its project and dataset"
    return None, f"{ref.raw} could be any of {', '.join(sorted(f.text() for f in fits))}"


@dataclass(frozen=True)
class Binding:
    state: Literal["compatible", "contradicted", "unknown"]
    reason: str
    changed: Ref | None = None
    denied: Ref | None = None


def differs(a: Ref, b: Ref) -> str | None:
    for label, x, y in (
        ("project", a.project, b.project),
        ("dataset", a.dataset, b.dataset),
        ("table", a.table, b.table),
    ):
        if x is not None and y is not None and x != y:
            return f"{label} {x} is not {y}"
    return None


def bind(changed: str | None, scope: str | None, denied: list[str], context: Iterable[Ref]) -> Binding:
    ref = parse(changed, scope)
    targets = [r for r in (parse(d) for d in denied) if r is not None]
    if ref is None or not targets:
        return Binding("unknown", "the changed resource or the denied resource is not named")
    pool = known([*context, *targets])
    if ref.kind == "table" and ref.dataset is None and not any(c.table == ref.table for c in pool):
        holder = next((t for t in targets if t.dataset == ref.table), None)
        if holder is not None:
            ref = Ref(holder.project, holder.dataset, None, ref.raw)
    whole, why = resolve(ref, pool) if ref.kind == "table" else (ref if ref.qualified else None, "")
    notes: list[tuple[str, str]] = []
    for target in targets:
        exact, note = resolve(target, pool)
        if (
            exact is None
            and not ref.qualified
            and ref.text() == target.text()
            and (ref.project, ref.dataset, ref.table) == (target.project, target.dataset, target.table)
            and not [c for c in pool if c.table == ref.table]
        ):
            return Binding(
                "compatible",
                f"the change and the denial both name {target.raw}, and no record names another {target.table} in any project or dataset",
                ref,
                target,
            )
        if exact is None:
            if gap := differs(ref, target):
                notes.append(
                    (
                        "contradicted",
                        f"the change is on {changed}; the denied resource is {target.raw} ({gap})",
                    )
                )
            else:
                notes.append(("unknown", f"the denied resource {note}"))
            continue
        if whole is not None and whole.text() == exact.text():
            reason = f"the change is on {exact.text()}, the resource that was denied" + (
                f" ({why})" if why else ""
            )
            return Binding("compatible", reason, whole, exact)
        if whole is not None and whole.covers(exact):
            reason = f"the change is on the {whole.kind} {whole.text()}, which contains {exact.text()}"
            return Binding("compatible", reason, whole, exact)
        if gap := differs(whole or ref, exact):
            notes.append(
                ("contradicted", f"the change is on {changed}; the denied resource is {exact.text()} ({gap})")
            )
        else:
            notes.append(("unknown", why or f"{changed} cannot be bound to {exact.text()}"))
    reason = "; ".join(dict.fromkeys(n for _, n in notes))
    if all(s == "contradicted" for s, _ in notes):
        return Binding("contradicted", reason, ref, None)
    return Binding("unknown", reason, ref, None)
