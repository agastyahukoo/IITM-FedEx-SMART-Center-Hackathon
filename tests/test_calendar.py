from datetime import UTC, datetime, timedelta

import pytest

from tracer.worker.analysis.calendar import learn

DAY = timedelta(days=1)
HOUR = timedelta(hours=1)
# A Monday
START = datetime(2026, 11, 2, 6, tzinfo=UTC)


def days(count: int, off: set[int]) -> list[datetime]:
    return [d for d in (START + DAY * n for n in range(count)) if d.weekday() not in off]


@pytest.mark.parametrize(
    ("count", "off", "said"),
    [
        (12, {5, 6}, "on Monday to Friday"),
        (15, {6}, "on Monday to Saturday"),
        (18, {2}, "on Monday, Tuesday, Thursday, Friday, Saturday, Sunday"),
    ],
)
def test_days_off_are_learned_from_past_runs(count: int, off: set[int], said: str) -> None:
    calendar = learn(days(count, off), DAY)
    assert calendar.days_off == off
    assert calendar.described() == said


def test_the_next_run_after_a_friday_is_on_monday() -> None:
    friday = START + 4 * DAY
    assert learn(days(12, {5, 6}), DAY).next_after(friday) == START + 7 * DAY


def test_one_missed_weekday_is_not_a_day_off() -> None:
    """A single Wednesday without a run may be the failure that is being looked into."""
    runs = [d for d in days(9, set()) if d != START + 2 * DAY]
    assert not learn(runs, DAY).days_off


def test_a_day_that_is_missed_only_sometimes_teaches_nothing() -> None:
    runs = [d for d in days(21, {5, 6}) if d != START + 8 * DAY]
    assert not learn(runs, DAY).days_off


def test_hours_off_need_three_days() -> None:
    def hourly(count: int) -> list[datetime]:
        first = START.replace(hour=7)
        return [first + DAY * d + HOUR * h for d in range(count) for h in range(12)]

    assert not learn(hourly(2), HOUR).hours_off
    calendar = learn(hourly(4), HOUR)
    assert calendar.described() == "between 07:00 and 18:59 UTC"
    evening = START.replace(hour=18)
    assert calendar.next_after(evening) == evening + 13 * HOUR


def test_a_short_history_or_a_weekly_job_keeps_the_plain_schedule() -> None:
    assert not learn(days(3, set()), DAY).described()
    assert learn([START + 7 * DAY * n for n in range(6)], 7 * DAY).next_after(START) == START + 7 * DAY
