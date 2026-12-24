from datetime import UTC, datetime

import pytest

from tracer.worker.analysis.alert_rule import read_rule

FIRED = datetime(2026, 12, 18, 10, 3, tzinfo=UTC)


@pytest.mark.parametrize(
    ("values", "comparator", "threshold"),
    [
        ({"metric": "row_count", "threshold": 90, "comparator": "above"}, "above", 90),
        ({"metric": "row_count", "threshold": 90, "comparator": "at_least"}, "at_least", 90),
        ({"metric": "row_count", "threshold": 90, "comparator": "At-Least"}, "at_least", 90),
        ({"metric": "row_count", "threshold": 50, "comparator": "below"}, "below", 50),
        ({"metric": "row_count", "threshold": 50, "comparator": "at_most"}, "at_most", 50),
        ({"metric": "row_count", "threshold": 50, "comparator": "<="}, "at_most", 50),
        ({"metric": "row_count", "threshold": 50, "comparator": "≥"}, "at_least", 50),
        ({"metric": "row_count", "threshold": "below 50"}, "below", 50),
        ({"metric": "row_count", "threshold": "50"}, "above", 50),
        ({"message": "Alert if row_count is fewer than 50 rows for the 10:00 batch"}, "below", 50),
        ({"message": "row count no more than 50 records"}, "at_most", 50),
        ({"message": "row count drops below a minimum of 120"}, "below", 120),
        ({"metric": "null_rate", "message": "null rate above 5%"}, "above", 0.05),
        ({"metric": "rows", "threshold": 10, "comparator": "gt"}, "above", 10),
    ],
)
def test_comparators_and_thresholds_are_read_in_every_supported_form(
    values: dict[str, object], comparator: str, threshold: float
) -> None:
    rule = read_rule(values, FIRED)
    assert (rule.comparator, rule.threshold, rule.unsupported) == (comparator, threshold, None)
    assert rule.explicit_table_rule()


@pytest.mark.parametrize(
    ("comparator", "observed", "breached"),
    [
        ("above", 100, False),
        ("at_least", 100, True),
        ("below", 100, False),
        ("at_most", 100, True),
        ("above", 101, True),
        ("below", 99, True),
        ("below", 0, True),
    ],
)
def test_equality_is_excluded_by_strict_and_included_by_inclusive_comparisons(
    comparator: str, observed: float, breached: bool
) -> None:
    rule = read_rule({"metric": "row_count", "threshold": 100, "comparator": comparator}, FIRED)
    assert rule.breached(observed) is breached


def test_an_unknown_comparator_is_kept_as_unsupported_not_guessed() -> None:
    rule = read_rule({"metric": "row_count", "threshold": 90, "comparator": "mystery"}, FIRED)
    assert rule.unsupported == "mystery" and rule.explicit_table_rule()


def test_the_structured_rule_wins_over_the_message_and_the_conflict_is_recorded() -> None:
    rule = read_rule(
        {
            "metric": "row_count",
            "threshold": 90,
            "comparator": "above",
            "message": "Alert if row_count is below 50",
        },
        FIRED,
    )
    assert (rule.comparator, rule.threshold) == ("above", 90)
    assert rule.conflicts == ("the message states below 50; the structured rule above 90 was used",)


def test_agreeing_message_records_no_conflict_and_ordinary_words_are_not_comparators() -> None:
    rule = read_rule(
        {
            "metric": "row_count",
            "threshold": 50,
            "comparator": "below",
            "message": "row_count below 50 rows, page 5",
        },
        FIRED,
    )
    assert rule.conflicts == ()


def test_a_clock_batch_in_the_message_resolves_to_the_alert_date() -> None:
    rule = read_rule(
        {"metric": "row_count", "threshold": 50, "message": "below 50 rows for the 10:00 batch"}, FIRED
    )
    assert rule.batch == datetime(2026, 12, 18, 10, 0, tzinfo=UTC)


def test_service_alerts_keep_their_previous_reading() -> None:
    rule = read_rule({"message": "error rate at least 5% over the last 10 minutes"}, FIRED)
    assert (rule.metric, rule.comparator, rule.threshold) == ("error_share", "at_least", 0.05)
    assert not rule.explicit_table_rule()
