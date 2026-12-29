import copy
from typing import Any

import pytest

from eval.run_final import gate

SOUND: dict[str, Any] = {
    "crashed": [],
    "confidently_wrong": [],
    "strict": {
        "scored": 36,
        "total": 36,
        "unsupported_packages": 0,
        "wrong_high_confidence": 0,
        "severity_errors": 0,
        "false_merges": 0,
        "outcomes": {"correct_edit": 17, "justified_abstention": 4, "no_edit": 15},
        "missed_safe_edits": [],
        "severity_unlabelled": [],
    },
    "diagnosable": {"verdict": {"right": 27, "of": 27}},
    "boundary": {"verdict": {"right": 9, "of": 9}},
}


def test_the_gate_opens_only_for_a_sound_run() -> None:
    assert gate(SOUND) == []


@pytest.mark.parametrize(
    ("place", "value", "reason"),
    [
        (("crashed",), ["f01"], "crashed: f01"),
        (("confidently_wrong",), ["f02"], "confidently wrong: f02"),
        (("strict", "unsupported_packages"), 1, "unsupported_packages: 1"),
        (("strict", "wrong_high_confidence"), 1, "wrong_high_confidence: 1"),
        (("strict", "severity_errors"), 1, "severity_errors: 1"),
        (("strict", "false_merges"), 1, "false_merges: 1"),
        (("strict", "scored"), 35, "only 35 of 36"),
        (("strict", "outcomes"), {"correct_edit": 16, "unsafe_edit": 1}, "unsafe_edit: 1"),
        (("strict", "outcomes"), {"correct_edit": 16, "incorrect_edit": 1}, "incorrect_edit: 1"),
        (("strict", "outcomes"), {"correct_edit": 16, "unlabelled_edit": 1}, "unlabelled_edit: 1"),
        (("strict", "outcomes"), {"incorrect_non_edit_advice": 1}, "incorrect_non_edit_advice: 1"),
        (("strict", "missed_safe_edits"), ["f03"], "without a recorded review: f03"),
        (("strict", "severity_unlabelled"), ["f09"], "no severity label: f09"),
        (("diagnosable", "verdict"), {"right": 26, "of": 27}, "diagnosable verdicts"),
        (("boundary", "verdict"), {"right": 8, "of": 9}, "boundary verdicts"),
    ],
)
def test_one_fault_closes_the_gate(place: tuple[str, ...], value: Any, reason: str) -> None:
    broken = copy.deepcopy(SOUND)
    held = broken
    for name in place[:-1]:
        held = held[name]
    held[place[-1]] = value
    assert [told for told in gate(broken) if reason in told]
