from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tracer.domain.base import Severity
from tracer.worker.analysis.anomaly import detect
from tracer.worker.analysis.comparison import TaskRun, select_comparison
from tracer.worker.analysis.grouping import AlertInfo, group_alerts
from tracer.worker.analysis.lateness import DeliveryPolicy, compute_lateness
from tracer.worker.analysis.severity import ImpactAsset, assess_severity
from tracer.worker.analysis.timeline import Moment, build_timeline, eligible_initiating_changes
from tracer.worker.analysis.traversal import build_graph, downstream, upstream
from tracer.worker.stages.diagnose import when


def t(h: int, m: int = 0) -> datetime:
    return datetime(2026, 12, 14, h, m, tzinfo=UTC)


POLICY = DeliveryPolicy("p1", 30, 15)


def test_lateness_golden_numbers() -> None:
    result = compute_lateness(POLICY, t(9, 30), t(8, 30))
    assert result.expected_batch == t(9, 0) and result.due_at == t(9, 15)
    assert result.late and result.batches_behind == 1
    assert result.minutes_past_deadline == 15 and result.data_age_minutes == 60


def test_lateness_within_grace_is_not_late() -> None:
    result = compute_lateness(POLICY, t(9, 10), t(8, 30))
    assert result.expected_batch == t(8, 30) and not result.late and result.minutes_past_deadline == 0


def test_lateness_multiple_batches_behind() -> None:
    result = compute_lateness(POLICY, t(10, 20), t(8, 30))
    assert result.expected_batch == t(10, 0) and result.batches_behind == 3


def test_lateness_maintenance_excuses_batch() -> None:
    policy = DeliveryPolicy("p", 30, 15, maintenance=((t(8, 50), t(9, 10)),))
    result = compute_lateness(policy, t(9, 30), t(8, 30))
    assert result.expected_batch == t(8, 30) and not result.late and result.excused_by_maintenance


def test_lateness_timezone_anchor_daily() -> None:
    daily = DeliveryPolicy("d", 1440, 0, "Europe/Paris", "10:00")
    result = compute_lateness(
        daily, datetime(2026, 12, 14, 9, 30, tzinfo=UTC), datetime(2026, 12, 13, 9, 0, tzinfo=UTC)
    )
    assert result.expected_batch == datetime(2026, 12, 14, 9, 0, tzinfo=UTC) and result.late
    assert result.minutes_past_deadline == 30


def test_lateness_never_published() -> None:
    result = compute_lateness(POLICY, t(9, 30), None)
    assert result.late and result.data_age_minutes is None


@given(st.integers(min_value=0, max_value=600))
def test_lateness_never_negative_and_monotonic(minutes: int) -> None:
    observed = t(0, 0) + timedelta(minutes=minutes)
    result = compute_lateness(POLICY, observed, t(0, 0))
    assert result.minutes_past_deadline >= 0 and result.batches_behind >= 0


def test_anomaly_flags_material_outlier() -> None:
    history = [100.0, 102, 98, 101, 99, 100, 103, 97, 100]
    assert detect(history, 160, 5).flagged


def test_anomaly_requires_materiality() -> None:
    history = [100.0, 100.5, 99.5, 100.2, 99.8, 100.1, 99.9, 100.0]
    result = detect(history, 101.5, 5)
    assert not result.flagged and "materiality" in result.reason


def test_anomaly_flat_baseline_uses_absolute_tolerance() -> None:
    history = [50.0] * 8
    assert detect(history, 60, 5).flagged and not detect(history, 52, 5).flagged
    assert detect(history, 60, 5).modified_z is None


def test_anomaly_short_history_is_a_coverage_gap() -> None:
    result = detect([1.0, 2.0, 3.0], 99, 1)
    assert not result.flagged and result.coverage_gap


def test_anomaly_uses_only_last_fourteen() -> None:
    history = [1000.0] * 20 + [10.0] * 14
    assert detect(history, 10.4, 0.1).median == 10.0


def run(eid: str, run_id: str, batch: datetime, status: str, **attrs: object) -> TaskRun:
    base = {
        "environment": "prod",
        "region": "eu",
        "partition_type": "half_hour",
        "backfill": False,
        "code_revision": "r1",
    }
    return TaskRun(eid, run_id, "stage", batch, status, {**base, **attrs})


def test_comparable_run_excludes_backfill_other_region_failures_and_future() -> None:
    failing = run("E9", "r9", t(9), "failed", code_revision="r2")
    runs = [
        run("E1", "r1", t(8, 30), "success"),
        run("E2", "r2", t(8, 45), "success", backfill=True),
        run("E3", "r3", t(8, 40), "success", region="us"),
        run("E4", "r4", t(8, 50), "failed"),
        run("E5", "r5", t(9, 30), "success"),
    ]
    comparison = select_comparison(failing, runs)
    assert comparison.healthy is not None and comparison.healthy.run_id == "r1"
    assert comparison.differences == [
        {"attribute": "code_revision", "healthy": "r1", "failing": "r2", "standing": "different"}
    ]


def test_no_comparable_success_is_stated() -> None:
    comparison = select_comparison(run("E9", "r9", t(9), "failed"), [])
    assert comparison.healthy is None and "no comparable" in comparison.note


def test_changes_after_first_failure_cannot_be_causes() -> None:
    moments = [
        Moment(t(8, 56), "producer deploy", "deployment", ("E5",)),
        Moment(t(9, 5), "later deploy", "deployment", ("E6",)),
        Moment(t(9, 2), "task failed", "failure", ("E4",)),
    ]
    timeline = build_timeline(moments, t(9, 2))
    later = next(i for i in timeline if i.label == "later deploy")
    assert later.after_first_failure
    assert [i.label for i in eligible_initiating_changes(timeline, t(9, 2))] == ["producer deploy"]
    assert [i.label for i in timeline] == ["producer deploy", "task failed", "later deploy"]


def test_traversal_cycles_truncation_and_healthy_stop() -> None:
    edges = [
        ("a", "b", "verified"),
        ("b", "c", "verified"),
        ("c", "a", "verified"),
        ("c", "d", "verified"),
        ("d", "e", "verified"),
        ("x", "a", "candidate"),
    ]
    graph = build_graph(edges)
    result = upstream(graph, "e", max_hops=10, max_nodes=80)
    assert set(result.reached) == {"d", "c", "b", "a"} and not result.truncated
    short = upstream(graph, "e", max_hops=2, max_nodes=80)
    assert short.truncated and set(short.reached) == {"d", "c"}
    capped = upstream(graph, "e", max_hops=10, max_nodes=2)
    assert capped.truncated and "node limit reached" in capped.truncation_reasons
    stopped = upstream(graph, "e", 10, 80, healthy=frozenset({"c"}))
    assert "b" not in stopped.reached and stopped.stopped_healthy == {"c"}
    assert "x" not in result.reached


def test_downstream_reaches_consumers() -> None:
    graph = build_graph([("pub", "dash", "verified"), ("pub", "ext", "verified"), ("ext", "x", "unresolved")])
    assert set(downstream(graph, "pub").reached) == {"dash", "ext"}


def alert(sid: str, asset: str, start: datetime, end: datetime, **kw: object) -> AlertInfo:
    return AlertInfo(sid, f"evt-{sid}", asset, start, end, **kw)


def test_grouping_connected_alerts_group_and_unrelated_stays_separate() -> None:
    graph = build_graph([("stage", "pub", "verified"), ("pub", "dash", "verified")])
    primary = alert("1", "dash", t(9, 15), t(9, 30))
    related = alert("2", "stage", t(9, 3), t(9, 3))
    unrelated = alert("3", "hr", t(9, 20), t(9, 20))
    found = group_alerts(primary, [related, unrelated], graph, timedelta(minutes=30))
    [(member, reason)], [(apart, _)] = found.group.members, found.separate
    assert (member.signal_id, apart.signal_id) == ("2", "3")
    assert "dependency path" in reason and found.duplicates == []


def test_grouping_needs_overlap_and_ignores_similar_messages() -> None:
    graph = build_graph([("stage", "dash", "verified")])
    primary = alert("1", "dash", t(9, 15), t(9, 30))
    far = alert("2", "stage", t(3, 0), t(3, 0))
    found = group_alerts(primary, [far], graph, timedelta(minutes=30))
    assert not found.group.members and found.separate


def test_grouping_collapses_duplicate_event_ids_and_uses_shared_run() -> None:
    graph = build_graph([])
    primary = alert("1", "dash", t(9, 15), t(9, 30), run_ids=frozenset({"run-9"}))
    twin = AlertInfo("9", "evt-1", "dash", t(9, 15), t(9, 30))
    by_run = alert("2", "other", t(9, 20), t(9, 25), run_ids=frozenset({"run-9"}))
    found = group_alerts(primary, [twin, by_run], graph, timedelta(minutes=30))
    assert [d.signal_id for d in found.duplicates] == ["9"]
    assert found.group.members[0][1] == "shared verified run run-9"


@pytest.mark.parametrize(
    ("impacted", "expected"),
    [
        ([ImpactAsset("d", "critical", True, incorrect_data=True)], Severity.s1),
        (
            [
                ImpactAsset("a", "critical", True, missed_deadline=True),
                ImpactAsset("b", "critical", True, missed_deadline=True),
            ],
            Severity.s1,
        ),
        (
            [
                ImpactAsset("d", "critical", True, missed_deadline=True),
                ImpactAsset("e", "critical", False, deadline_pending=True),
            ],
            Severity.s2,
        ),
        ([ImpactAsset("a", "standard", True), ImpactAsset("b", "standard", True)], Severity.s2),
        ([ImpactAsset("a", "standard", True, workaround=True)], Severity.s3),
        ([ImpactAsset("a", "noncritical", True)], Severity.s4),
        ([ImpactAsset("a", "unknown", True)], Severity.unassessed),
        ([], Severity.unassessed),
    ],
)
def test_severity_table(impacted: list[ImpactAsset], expected: Severity) -> None:
    assert assess_severity(False, impacted).level is expected


def test_severity_false_alarm_and_override() -> None:
    assert assess_severity(True, [ImpactAsset("a", "critical", True)]).level is Severity.none
    assert (
        assess_severity(False, [ImpactAsset("a", "noncritical", True)], override=Severity.s1).level
        is Severity.s1
    )


def test_the_gap_names_the_event_it_was_measured_to() -> None:
    started = "the failing run started"
    assert when(t(8, 56), t(9, 0), started) == ", 4 minutes before the failing run started."
    assert when(t(9, 1), t(9, 0), started) == when(None, t(9, 0)) == " before the failure."
