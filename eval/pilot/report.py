from typing import Any

HEADINGS = {
    "blocked": "Blocked. Tracer must not go into production until each point is resolved and retested.",
    "rehearsal": "Rehearsal only. These are not customer results and support no claim about Tracer.",
    "incomplete": "Incomplete. No conclusion can be drawn yet.",
    "no_thresholds": "No decision. Thresholds chosen after seeing the results would not count.",
    "not_met": "The agreed thresholds were not met.",
    "met": "The agreed thresholds were met. Security review and commercial sign-off are separate steps.",
}
ARMS = {"alone": "Analyst alone", "with_tracer": "Analyst with Tracer", "tracer": "Tracer alone"}
SCORES = {
    "diagnosis_correct": "Correct diagnosis, incidents and false alarms",
    "safe_refusals": "Declined to conclude, where nobody could",
    "false_escalations": "Escalated a false alarm",
    "unsupported_high_confidence": "High confidence, but wrong or unsupported",
    "correct_actionable_advice": "Correct change, where one is warranted",
    "unsafe_advice": "Unsafe advice",
}
TIMES = {
    "first_useful_evidence": "Minutes to the first useful evidence",
    "verified_diagnosis": "Minutes to a diagnosis later judged correct",
    "engineer_minutes": "Engineer minutes",
}
KINDS = {
    "incident": "known causes",
    "false_alarm": "false alarms",
    "unknown": "unknown causes",
    "incomplete": "incomplete evidence",
}


def rate(s: dict[str, Any]) -> str:
    if s["value"] is None:
        return "not measured"
    return f"{s['hits']} of {s['of']} ({s['low']:.0%} to {s['high']:.0%})"


def middle(s: dict[str, Any]) -> str:
    if s["median"] is None:
        return "not measured"
    left = f", {s['missing']} not reached" if s["missing"] else ""
    return f"{s['median']:.0f} ({s['low']:.0f} to {s['high']:.0f}), n={s['samples']}{left}"


def table(head: list[str], rows: list[list[str]]) -> list[str]:
    lines = [head, ["---"] * len(head), *rows]
    return [f"| {' | '.join(c.replace('|', '/').replace(chr(10), ' ') for c in row)} |" for row in lines]


def money(amount: float | None, currency: str) -> str:
    return "not measured" if amount is None else f"{amount:,.0f} {currency}"


def value_lines(told: dict[str, Any]) -> list[str]:
    if (found := told["value"]) is None:
        return ["Not calculated. It needs cost figures from the customer and incidents worked both ways."]
    given, cash = found["assumptions"], found["assumptions"]["currency"]
    yearly = found["yearly"]
    return [
        f"This is an estimate from assumptions that {given['supplied_by']} supplied, not a saving that was observed.",
        "",
        *table(
            ["Assumption or result", "Value"],
            [
                ["Engineer hour", money(given["engineer_hour"], cash)],
                ["Incidents a year", f"{given['incidents_per_year']:,}"],
                ["Running Tracer for a year", money(given["deployment_per_year"], cash)],
                ["Running cost per incident", f"{found['deployment_per_incident']:,.2f} {cash}"],
                ["Integration, once", money(found["first_year_integration"], cash)],
                ["Yearly value after running costs", money(yearly["mean"], cash)],
                [
                    "The same at the ends of the interval",
                    f"{money(yearly['low'], cash)} to {money(yearly['high'], cash)}",
                ],
            ],
        ),
    ]


def render(told: dict[str, Any]) -> str:
    saved, tracer = told["minutes_saved"], told["tracer"]
    kinds = ", ".join(f"{KINDS[k]} {count}" for k, count in told["kinds"].items())
    span = (
        f" (95% interval {saved['low']:.0f} to {saved['high']:.0f})"
        if saved["low"] is not None
        else " (too few for an interval)"
    )
    lines = [
        "# Tracer pilot report",
        "",
        f"**{HEADINGS[told['decision']]}**",
        "",
        *[f"- {reason}" for reason in told["reasons"]],
        "",
        "## What was compared",
        "",
        f"{told['cases']} incidents ({kinds}). {told['analysts']} analysts recorded {told['sessions']} sessions."
        " Each incident was given to some analysts with Tracer's report and to others without it, balanced by kind"
        " and difficulty. Nobody saw the same incident twice.",
        "",
        f"Tracer ran at commit {tracer['commit']} with"
        f" {'the local model' if tracer['model']['mode'] == 'model' else 'rules only'}, without access to the answers.",
        "",
    ]
    if told["below_target"]:
        lines += ["The study has fewer than 30 incidents, so treat every figure as an indication.", ""]
    lines += [
        "## Results",
        "",
        *table(
            ["Measure", *ARMS.values()],
            [[label, *(rate(told["scores"][arm][name]) for arm in ARMS)] for name, label in SCORES.items()],
        ),
        "",
        "Shares show 95% Wilson intervals. They assume independent answers, so they are too narrow when several"
        " analysts worked on one incident the same way.",
        "",
        *table(
            ["Median (middle half)", ARMS["alone"], ARMS["with_tracer"]],
            [
                [label, *(middle(told["times"][arm][name]) for arm in told["times"])]
                for name, label in TIMES.items()
            ],
        ),
        "",
        "Engineer minutes saved per incident: "
        + (
            "not measured."
            if saved["mean"] is None
            else f"{saved['mean']:.0f}{span}, over {saved['incidents']} incidents."
        ),
        "",
        f"Adjudicators agreed fully on {rate(told['agreement'])} answers before any tiebreak.",
        "",
        "## Review and resolution",
        "",
        f"- Tracer reports approved by the analyst: {rate(told['review']['accepted'])}",
        f"- Of those, judged correct and not unsafe: {rate(told['review']['accepted_and_right'])}",
        f"- Incidents a person confirmed as fixed: {told['resolutions']['confirmed_fixed']} of"
        f" {told['resolutions']['reported']} reported. An approval does not show that anything was fixed.",
        "",
        "## Where Tracer or an analyst using it went wrong",
        "",
    ]
    lines += (
        table(
            ["Incident", "Answer from", "Confidence", "Diagnosis", "Advice"],
            [
                [f["case"], ARMS[f["arm"]], f["confidence"], f["diagnosis"], f["advice"]]
                for f in told["failures"]
            ],
        )
        if told["failures"]
        else ["None among the settled answers."]
    )
    lines += ["", "## Cost and value", "", *value_lines(told), ""]
    lines += [
        f"Tracer took {middle({**tracer['seconds'], 'missing': 0})} seconds per incident, made"
        f" {middle({**tracer['source_calls'], 'missing': 0})} source calls and used {tracer['tokens']:,} model tokens."
        f" Integration took {told['integration_hours'] if told['integration_hours'] is not None else 'an unrecorded number of'} hours.",
        "",
        "## Agreed thresholds",
        "",
    ]
    lines += (
        table(
            ["Measure", "Applies to", "Wanted", "Observed", "Met"],
            [
                [
                    SCORES.get(t["measure"], "Engineer minutes saved per incident"),
                    ARMS[t["arm"]],
                    t["wanted"],
                    "not measured" if t["observed"] is None else f"{t['observed']:.2f}",
                    {True: "yes", False: "no", None: "not measured"}[t["met"]],
                ]
                for t in told["thresholds"]
            ],
        )
        if told["thresholds"]
        else ["None were agreed."]
    )
    lines += ["", "## Customer feedback", ""]
    lines += [f"> {' '.join(f.split())}\n" for f in told["feedback"]] or ["None was supplied."]
    lines += ["", "## Open work", ""]
    lines += [f"- {name}: {count}" for name, count in told["open_work"].items()]
    return "\n".join(lines) + "\n"
