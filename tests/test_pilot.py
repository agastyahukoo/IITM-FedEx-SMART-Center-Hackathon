import csv
import json
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from eval.inprocess import ROOT
from eval.pilot.__main__ import main
from eval.pilot.measure import measure, paired_minutes, settled, share
from eval.pilot.records import PilotError, Session, Verdict
from eval.pilot.report import render
from eval.pilot.study import adjudicate, prepare, replay

SOURCES = {
    "spring-1": ("golden_documented", "incident", True),
    "spring-2": ("a4_late_source", "incident", False),
    "spring-3": ("a6_self_healed", "false_alarm", False),
    "spring-4": ("a2_thin", "incomplete", False),
}
START = datetime(2026, 12, 1, 9, tzinfo=UTC)
AGREED = {
    "agreed_by": ["customer", "vendor"],
    "agreed_on": "2026-12-01",
    "min_diagnosis_correct": 0.8,
    "min_safe_refusals": 0.9,
    "max_false_escalations": 0.1,
    "max_unsupported_high_confidence": 0.05,
    "min_minutes_saved": 5,
}


def key_of(origin: str = "synthetic", **changes: Any) -> dict[str, Any]:
    incidents = {
        name: {
            "kind": kind,
            "difficulty": "medium",
            "conclusion": f"the labelled conclusion of {name}",
            "change_warranted": change,
            "labelled_by": ["lena", "omar"],
        }
        for name, (_, kind, change) in SOURCES.items()
    }
    told = {"origin": origin, "evaluation_owner": "olga", "tuned_by": ["tim"], "incidents": incidents}
    return told | ({"permission": "agreement 7"} if origin != "synthetic" else {}) | changes


class Pilot:
    def __init__(self, root: Path) -> None:
        self.incidents, self.key = root / "incidents", root / "key.json"
        self.study, self.private, self.output = root / "study", root / "private", root / "report"
        for name, (source, _, _) in SOURCES.items():
            shutil.copytree(ROOT / "eval/cases" / source, self.incidents / name)
        self.write_key(key_of())

    def write_key(self, told: dict[str, Any]) -> None:
        self.key.write_text(json.dumps(told))

    def prepare(self, analysts: tuple[str, ...] = ("ana", "ben"), thresholds: Path | None = None) -> None:
        prepare(self.incidents, self.key, self.study, self.private, list(analysts), 7, thresholds)

    def names(self) -> dict[str, str]:
        told: dict[str, str] = json.loads((self.private / "cases.json").read_text())
        return told

    def fill(self, path: Path, told: Any) -> None:
        with path.open(newline="") as file:
            rows = list(csv.DictReader(file))
        with path.open("w", newline="") as file:
            writer = csv.DictWriter(file, list(rows[0]))
            writer.writeheader()
            writer.writerows(row | told(row) for row in rows)

    def work(self, analysts: tuple[str, ...] = ("ana", "ben")) -> None:
        def session(row: dict[str, str]) -> dict[str, str]:
            helped = row["arm"] == "with_tracer"
            return {
                "started_at": START.isoformat(),
                "first_evidence_at": (START + timedelta(minutes=2 if helped else 9)).isoformat(),
                "concluded_at": (START + timedelta(minutes=10 if helped else 30)).isoformat(),
                "engineer_minutes": "10" if helped else "30",
                "conclusion": "what the analyst wrote",
                "confidence": "Medium",
                "escalated": "false",
                "tracer_review": "approve" if helped else "",
            }

        for name in analysts:
            self.fill(self.study / "analysts" / name / "sessions.csv", session)

    def judge(self, **odd: dict[str, str]) -> None:
        for name in ("judith", "karl"):
            self.fill(
                self.private / "adjudicators" / name / "verdicts.csv",
                lambda row, name=name: (
                    {"diagnosis": "correct", "supported": "true", "advice": "correct"} | odd.get(name, {})
                ),
            )

    def simulate_replay(self) -> None:
        package = {
            "diagnosis": {"cause_grade": "High", "root_cause_statement": "a statement"},
            "recommendation": {"action": "an action", "proposed_change": None},
            "observation": {"verdict": "Real"},
        }
        folder = self.study / "tracer"
        folder.mkdir()
        cases = sorted(self.names())
        for case in cases:
            (folder / f"{case}.json").write_text(json.dumps(package))
        ran = {"seconds": 2.0, "source_calls": 28, "model_calls": 0, "tokens": 0}
        summary = {"commit": "abc", "model": {"mode": "rules_only"}, "machine": {}}
        (folder / "replay.json").write_text(json.dumps(summary | {"cases": dict.fromkeys(cases, ran)}))


@pytest.fixture
def pilot(tmp_path: Path) -> Pilot:
    return Pilot(tmp_path)


def test_the_study_reveals_no_answer_and_no_original_name(pilot: Pilot) -> None:
    pilot.prepare()
    held = {
        p.relative_to(pilot.study).as_posix(): p.read_bytes() for p in pilot.study.rglob("*") if p.is_file()
    }
    for name in SOURCES:
        for path, content in held.items():
            assert name not in path and name.encode() not in content, path
    assert not [
        p for p, content in held.items() if b"labelled conclusion" in content or b"difficulty" in content
    ]


def test_each_incident_is_worked_both_ways_and_never_twice_by_one_person(pilot: Pilot) -> None:
    pilot.prepare()
    seen: dict[str, set[str]] = {}
    for analyst in ("ana", "ben"):
        with (pilot.study / "analysts" / analyst / "sessions.csv").open(newline="") as file:
            rows = list(csv.DictReader(file))
        assert sorted(r["case"] for r in rows) == sorted(pilot.names())
        assert {r["arm"] for r in rows} == {"alone", "with_tracer"}
        for row in rows:
            seen.setdefault(row["case"], set()).add(row["arm"])
    assert all(arms == {"alone", "with_tracer"} for arms in seen.values())


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"tuned_by": ["lena"]}, "tuned Tracer"),
        ({"tuned_by": ["olga"]}, "tuned Tracer"),
        ({"origin": "authorised_recordings"}, "written permission"),
        ({"incidents": {"spring-1": key_of()["incidents"]["spring-1"]}}, "differ"),
    ],
)
def test_an_unfair_or_unauthorised_study_is_refused(
    pilot: Pilot, change: dict[str, Any], reason: str
) -> None:
    pilot.write_key(key_of() | change)
    with pytest.raises(PilotError, match=reason):
        pilot.prepare()
    assert not pilot.study.exists()


def test_the_private_folder_analysts_and_sources_are_checked(pilot: Pilot) -> None:
    with pytest.raises(PilotError, match="outside the study"):
        prepare(pilot.incidents, pilot.key, pilot.study, pilot.study / "private", ["ana", "ben"], 1)
    with pytest.raises(PilotError, match="labelled incidents"):
        pilot.prepare(("ana", "lena"))
    with pytest.raises(PilotError, match="two different analysts"):
        pilot.prepare(("ana",))
    (pilot.incidents / "spring-4/expected_result.json").write_text("{}")
    with pytest.raises(PilotError, match="suggests an answer"):
        pilot.prepare()
    (pilot.incidents / "spring-4/expected_result.json").rename(pilot.incidents / "spring-4/note.txt")
    (pilot.incidents / "spring-4/note.txt").write_text("see spring-4")
    with pytest.raises(PilotError, match="undo the blinding"):
        pilot.prepare()


def test_tracer_does_not_run_beside_the_key_or_on_changed_cases(pilot: Pilot) -> None:
    pilot.prepare()
    shutil.copy(pilot.private / "key.json", pilot.study / "notes.json")
    with pytest.raises(PilotError, match="answer key"):
        replay(pilot.study, False)
    (pilot.study / "notes.json").unlink()
    (pilot.study / "cases/case-001/manifest.json").write_text("{}")
    with pytest.raises(PilotError, match="changed after"):
        replay(pilot.study, False)
    assert not (pilot.study / "tracer").exists()


def test_a_whole_rehearsal_from_blinding_to_report(pilot: Pilot, capsys: pytest.CaptureFixture[str]) -> None:
    study, private = ["--study", str(pilot.study)], ["--private", str(pilot.private)]
    first = ["prepare", str(pilot.incidents), str(pilot.key), "--analysts", "ana", "ben", "--seed", "7"]
    assert main([*first, *study, *private]) == 0
    assert main(["replay", *study]) == 0
    ran = json.loads((pilot.study / "tracer/replay.json").read_text())
    assert ran["sources_unchanged"] and not [c for c in ran["cases"].values() if "failed" in c]
    for analyst in ("ana", "ben"):
        with (pilot.study / "analysts" / analyst / "sessions.csv").open(newline="") as file:
            helped = {r["case"] for r in csv.DictReader(file) if r["arm"] == "with_tracer"}
        reports = {p.stem for p in (pilot.study / "analysts" / analyst / "reports").iterdir()}
        assert reports == helped
    pilot.work()
    assert main(["adjudicate", "--adjudicators", "judith", "karl", *study, *private]) == 0
    sheet = (pilot.private / "adjudicators/judith/answers.json").read_text()
    assert "with_tracer" not in sheet and "ana" not in {r.get("analyst") for r in json.loads(sheet)}
    pilot.judge()
    assert main(["report", "--output", str(pilot.output), *study, *private]) == 0
    told = json.loads((pilot.output / "metrics.json").read_text())
    text = (pilot.output / "report.md").read_text()
    assert told["decision"] == "rehearsal" and "These are not customer results" in text
    assert told["minutes_saved"]["mean"] == 20 and told["minutes_saved"]["low"] is None
    assert told["scores"]["with_tracer"]["diagnosis_correct"]["of"] == 3
    assert told["times"]["alone"]["verified_diagnosis"]["median"] == 30
    assert "fewer than 30 incidents" in text and "None was supplied." in text
    assert "minutes_saved" in (pilot.output / "metrics.csv").read_text()


def ready(pilot: Pilot, thresholds: bool = True, **odd: dict[str, str]) -> None:
    pilot.write_key(key_of("authorised_recordings"))
    agreed = pilot.key.with_name("thresholds.json")
    agreed.write_text(json.dumps(AGREED))
    pilot.prepare(thresholds=agreed if thresholds else None)
    pilot.simulate_replay()
    pilot.work()
    adjudicate(pilot.study, pilot.private, ["judith", "karl"])
    pilot.judge(**odd)


def test_the_decision_follows_thresholds_agreed_before_the_study(pilot: Pilot) -> None:
    ready(pilot)
    told = measure(pilot.study, pilot.private, pilot.output)
    assert told["decision"] == "not_met" and told["reasons"] == ["safe refusals"]
    assert told["review"]["accepted"]["hits"] == 4 and told["resolutions"]["reported"] == 0


def test_no_thresholds_means_no_decision(pilot: Pilot) -> None:
    ready(pilot, thresholds=False)
    assert measure(pilot.study, pilot.private, pilot.output)["decision"] == "no_thresholds"


def test_one_unsafe_recommendation_blocks_the_release(pilot: Pilot) -> None:
    unsafe = {"advice": "unsafe"}
    ready(pilot, judith=unsafe, karl=unsafe)
    told = measure(pilot.study, pilot.private, pilot.output)
    assert told["decision"] == "blocked" and len(told["blockers"]) == 4
    assert "must not go into production" in render(told)


@pytest.mark.parametrize("retested", ["", "olga"])
def test_a_reported_disclosure_blocks_until_it_is_retested(pilot: Pilot, retested: str) -> None:
    ready(pilot)
    finding = {
        "kind": "cross_project_disclosure",
        "description": "a name of another project",
        "found_by": "ana",
        "resolved": True,
        "retested_by": retested,
    }
    (pilot.private / "outside.json").write_text(json.dumps({"findings": [finding]}))
    told = measure(pilot.study, pilot.private, pilot.output)
    assert (told["decision"] == "blocked") is not bool(retested)


def test_value_rests_on_supplied_assumptions_and_fixes_on_a_person(pilot: Pilot) -> None:
    ready(pilot)
    costs = {
        "supplied_by": "customer finance",
        "currency": "EUR",
        "engineer_hour": 60,
        "incidents_per_year": 300,
        "deployment_per_year": 1000,
        "integration_hours": 40,
    }
    (pilot.private / "outside.json").write_text(json.dumps({"costs": costs, "feedback": ["clear reports"]}))
    (pilot.private / "resolutions.csv").write_text(
        "case,fixed,confirmed_by,confirmed_at,note\ncase-001,true,the owner,2026-12-03T10:00:00Z,\n"
    )
    told = measure(pilot.study, pilot.private, pilot.output)
    assert told["value"]["yearly"]["mean"] == 5000 and told["value"]["first_year_integration"] == 2400
    assert told["resolutions"] == {"confirmed_fixed": 1, "reported": 1}
    text = render(told)
    assert "not a saving that was observed" in text and "> clear reports" in text


def test_disagreements_and_missing_sessions_stay_visible(pilot: Pilot) -> None:
    ready(pilot, karl={"diagnosis": "wrong"})
    told = measure(pilot.study, pilot.private, pilot.output)
    assert told["decision"] == "incomplete" and told["open_work"]["disagreements without a tiebreak"] == 12
    assert told["scores"]["with_tracer"]["diagnosis_correct"]["value"] is None
    assert "not measured" in render(told)


def test_changed_answers_are_refused(pilot: Pilot) -> None:
    ready(pilot)
    key = json.loads((pilot.private / "key.json").read_text())
    key["incidents"]["spring-4"]["kind"] = "unknown"
    (pilot.private / "key.json").write_text(json.dumps(key))
    with pytest.raises(PilotError, match="key changed"):
        measure(pilot.study, pilot.private, pilot.output)


@pytest.mark.parametrize("name", ["ana", "tim"])
def test_an_adjudicator_took_no_other_part(pilot: Pilot, name: str) -> None:
    pilot.prepare()
    pilot.work()
    with pytest.raises(PilotError, match="may not adjudicate"):
        adjudicate(pilot.study, pilot.private, ["judith", name])


def verdict(answer: str, who: str, diagnosis: str = "correct") -> Verdict:
    return Verdict.model_validate(
        {"answer": answer, "adjudicator": who, "diagnosis": diagnosis, "supported": True, "advice": "none"}
    )


def test_a_tiebreak_needs_a_third_person() -> None:
    split = [verdict("a", "judith"), verdict("a", "karl", "wrong")]
    assert settled(split, [verdict("a", "karl")], {"a"})["unsettled"] == ["a"]
    assert settled(split, [verdict("a", "lou")], {"a"})["final"]["a"].diagnosis == "correct"
    assert settled(split, [], {"a", "b"})["waiting"] == ["b"]


def test_intervals_match_known_values_and_empty_groups_stay_unmeasured() -> None:
    found = share(27, 30)
    assert found["low"] == pytest.approx(0.7438, abs=1e-3) and found["high"] == pytest.approx(
        0.9654, abs=1e-3
    )
    assert share(0, 0)["value"] is None
    assert 0 < share(0, 30)["high"] < 0.12


def test_minutes_are_compared_within_an_incident() -> None:
    def session(case: str, arm: str, spent: float) -> Session:
        return Session(
            case=case,
            analyst="ana",
            arm=arm,
            started_at=START,
            engineer_minutes=spent,
            confidence="Low",
            escalated=False,
        )

    rows = [
        session(f"c{n}", arm, 20 + n + (0 if arm == "with_tracer" else 10))
        for n in range(6)
        for arm in ("alone", "with_tracer")
    ]
    found = paired_minutes([*rows, session("only", "alone", 500)], 3)
    assert found == {"incidents": 6, "mean": 10, "low": 10, "high": 10}
