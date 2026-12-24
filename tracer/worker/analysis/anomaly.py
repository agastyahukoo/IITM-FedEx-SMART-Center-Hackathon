import re
import statistics
from dataclasses import dataclass


@dataclass(frozen=True)
class Anomaly:
    flagged: bool
    modified_z: float | None
    median: float | None
    mad: float | None
    change: float | None
    reason: str
    coverage_gap: str | None = None


SHARE = re.compile(r"_(?:rate|ratio|fraction|share)$")


def materiality_of(metric: str, floors: dict[str, float]) -> float:
    share = floors.get("null_rate") if SHARE.search(metric) else None
    return floors.get(metric, share if share is not None else floors.get("default", 1.0))


def modified_z(values: list[float], observed: float) -> tuple[float | None, float, float]:
    median = statistics.median(values)
    mad = statistics.median([abs(v - median) for v in values])
    if mad == 0:
        return None, median, mad
    return 0.6745 * abs(observed - median) / mad, median, mad


SHORTEST = 2


def far_outside(recent: list[float], observed: float, materiality: float) -> Anomaly | None:
    median = statistics.median(recent)
    spread = max(recent) - min(recent)
    change = abs(observed - median)
    if change <= max(materiality, 5 * spread, abs(median) / 2):
        return None
    return Anomaly(
        True,
        None,
        median,
        None,
        change,
        f"short history of {len(recent)} points: more than five times their spread and half their median",
    )


def detect(
    history: list[float],
    observed: float,
    materiality: float,
    window: int = 14,
    min_points: int = 7,
    threshold: float = 3.5,
    reported: bool = False,
    least_share: float = 0.0,
) -> Anomaly:
    recent = history[-window:]
    if (
        reported
        and SHORTEST <= len(recent) < min_points
        and (short := far_outside(recent, observed, materiality))
    ):
        return short
    if len(recent) < min_points:
        return Anomaly(
            False,
            None,
            None,
            None,
            None,
            "insufficient history",
            f"only {len(recent)} comparable points, need {min_points}",
        )
    score, median, mad = modified_z(recent, observed)
    change = abs(observed - median)
    materiality = max(materiality, least_share * abs(median))
    if score is None:
        flagged = change > materiality
        return Anomaly(
            flagged,
            None,
            median,
            mad,
            change,
            "flat baseline: absolute tolerance" if flagged else "within absolute tolerance",
        )
    flagged = score > threshold and change >= materiality
    reason = (
        "modified z above threshold and change material"
        if flagged
        else (
            "modified z above threshold but change below materiality floor"
            if score > threshold
            else "within normal range"
        )
    )
    return Anomaly(flagged, score, median, mad, change, reason)
