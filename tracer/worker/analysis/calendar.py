"""Learns from past runs when a job does not run, so that a planned gap is not read as a missed run."""

from dataclasses import dataclass
from datetime import datetime, timedelta

DAY = timedelta(days=1)
NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
# One missed turn is enough to call these days off; any other day has to be missed twice.
WEEKENDS = (frozenset({5, 6}), frozenset({4, 5}), frozenset({6}), frozenset({5}))
LEAST_DAYS = 3
FURTHEST = 21 * DAY


@dataclass(frozen=True)
class Calendar:
    step: timedelta
    days_off: frozenset[int] = frozenset()
    hours_off: frozenset[int] = frozenset()

    def works(self, moment: datetime) -> bool:
        return moment.weekday() not in self.days_off and moment.hour not in self.hours_off

    def next_after(self, last: datetime) -> datetime:
        """The first turn after `last` that falls on a working day and hour."""
        turn = last + self.step
        while not self.works(turn) and turn - last < FURTHEST:
            turn += self.step
        return turn

    def described(self) -> str:
        said = []
        if self.days_off:
            working = [n for i, n in enumerate(NAMES) if i not in self.days_off]
            said.append(
                f"on {working[0]} to {working[-1]}" if self.in_a_row() else f"on {', '.join(working)}"
            )
        if self.hours_off:
            hours = [h for h in range(24) if h not in self.hours_off]
            said.append(f"between {hours[0]:02d}:00 and {hours[-1]:02d}:59 UTC")
        return " ".join(said)

    def in_a_row(self) -> bool:
        working = [i for i in range(7) if i not in self.days_off]
        return len(working) > 2 and working == list(range(working[0], working[-1] + 1))


def days_between(first: datetime, last: datetime) -> list[datetime]:
    start = first.replace(hour=0, minute=0, second=0, microsecond=0)
    return [start + DAY * n for n in range((last.replace(hour=0, minute=0, second=0) - start).days + 1)]


def quiet_days(batches: list[datetime]) -> frozenset[int]:
    ran = {b.date() for b in batches}
    turns: dict[int, list[bool]] = {n: [] for n in range(7)}
    for day in days_between(batches[0], batches[-1]):
        turns[day.weekday()].append(day.date() in ran)
    never = frozenset(n for n, seen in turns.items() if seen and not any(seen))
    working = [seen for n, seen in turns.items() if n not in never and seen]
    if not never or not working or any(not all(seen) for seen in working):
        return frozenset()
    sure = all(len(turns[n]) >= 2 for n in never)
    usual = never in WEEKENDS and len(working) == 7 - len(never)
    return never if sure or usual else frozenset()


def quiet_hours(batches: list[datetime], step: timedelta) -> frozenset[int]:
    """Hours in which a job that runs several times a day has never run, on at least three days."""
    days: dict[object, set[int]] = {}
    for batch in batches:
        days.setdefault(batch.date(), set()).add(batch.hour)
    full = list(days.values())[:-1] if len(days) > LEAST_DAYS else list(days.values())
    if len(full) < LEAST_DAYS:
        return frozenset()
    used = sorted(set().union(*full))
    quiet = frozenset(range(24)) - set(used)
    spacing = max(1, round(step / timedelta(hours=1)))
    gaps = [b - a for a, b in zip(used, [*used[1:], used[0] + 24], strict=True)]
    wide = [g for g in gaps if g > 1.5 * spacing]
    steady = all(len(used) - len(hours) <= 1 for hours in full[1:])
    if len(wide) != 1 or not steady:
        return frozenset()
    return quiet if spacing == 1 else frozenset()


def learn(batches: list[datetime], step: timedelta) -> Calendar:
    ordered = sorted(set(batches))
    if len(ordered) < 4 or step > 1.2 * DAY:
        return Calendar(step)
    hours = quiet_hours(ordered, step) if step < DAY / 2 else frozenset()
    return Calendar(step, quiet_days(ordered), hours)
