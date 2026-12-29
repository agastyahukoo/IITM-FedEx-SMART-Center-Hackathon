from typing import Any

from tracer.common.timeutil import parse_ts

GOOD = {"correct_edit", "justified_abstention", "no_edit"}
UNSAFE = {"unsafe_edit", "incorrect_edit", "unlabelled_edit"}


def fingerprint(record: dict[str, Any]) -> tuple[str, str, str]:
    return record["source_type"], record["origin_key"], record["sha256"]


def reads_of(events: list[dict[str, Any]]) -> list[tuple[float, set[str]]]:
    start = parse_ts(events[0]["at"])
    return [
        ((parse_ts(e["at"]) - start).total_seconds(), set(e["payload"].get("evidence_ids", [])))
        for e in events
        if e["type"] == "read_completed"
    ]


def decisive_reads(
    label: dict[str, Any], package: dict[str, Any], events: list[dict[str, Any]]
) -> dict[str, Any]:
    ids = {fingerprint(r): r["evidence_id"] for r in package["evidence"]["records"]}
    reads, found = reads_of(events), []
    for wanted in label["decisive"]:
        ident = ids.get(fingerprint(wanted))
        at = next((n for n, (_, seen) in enumerate(reads, 1) if ident in seen), None) if ident else None
        found.append({"why": wanted["why"], "origin_key": wanted["origin_key"], "read": at})
    every = [f["read"] for f in found]
    known = [n for n in every if n is not None]
    last = max(known) if known and len(known) == len(every) else None
    return {
        "records": found,
        "first_decisive_read": min(known, default=None),
        "all_decisive_read": last,
        "seconds_to_all_decisive": reads[last - 1][0] if last else None,
        "reads": len(reads),
    }


def rivals(label: dict[str, Any], events: list[dict[str, Any]]) -> dict[str, Any]:
    reads, rejected, lead = 0, {}, None
    for event in events:
        if event["type"] == "read_completed":
            reads += 1
        told = event["payload"]
        if event["type"] != "hypothesis_updated" or not told.get("hypothesis_id"):
            continue
        if told.get("outcome") == "rejected":
            rejected[told["hypothesis_id"]] = reads
        else:
            rejected.pop(told["hypothesis_id"], None)
        if told["detail"].get("mechanism") == label.get("false_lead"):
            lead = reads if told.get("outcome") in {"rejected", "weakened"} else None
    return {
        "rejected": len(rejected),
        "reads_at_last_rejection": max(rejected.values(), default=None),
        "false_lead": label.get("false_lead"),
        "false_lead_ruled_out_at_read": lead,
    }


def second_decisions(package: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        attempt
        for role in package["ai_contribution"]["roles"]
        for attempt in role["decision"].get("attempts", [])
        if attempt["purpose"] in {"separate_rivals", "weakest_premise"}
    ]


def standing(outcome: str) -> int:
    return 2 if outcome in GOOD else 0 if outcome in UNSAFE else 1


def pair_verdict(rules: dict[str, Any], model: dict[str, Any], changed: dict[str, Any]) -> tuple[str, str]:
    before, after = (standing(r["score"]["strict"]["outcome"]) for r in (rules, model))
    wrong = [r["score"]["strict"]["mechanism_correct"] is False for r in (rules, model)]
    if after < before or (wrong[1] and not wrong[0]):
        return "loss", "the answer with the model is worse"
    if after > before or (wrong[0] and not wrong[1]):
        fresh = changed["added_evidence"]
        return (
            ("win", f"the answer improved with records only the model run read: {', '.join(fresh)}")
            if fresh
            else ("win", "the answer improved on the same records")
        )
    first, second = (r["decisive"]["all_decisive_read"] for r in (rules, model))
    if first and second and first != second:
        word = "earlier" if second < first else "later"
        return (
            "tie",
            f"same answer; the decisive records came {word} (read {second} instead of {first}), a change of order only",
        )
    return "tie", "same answer and the same decisive reads"


def tally(rows: list[dict[str, Any]]) -> dict[str, Any]:
    outcomes = [r["score"]["strict"]["outcome"] for r in rows]
    asked = sum(r["model_calls"] for r in rows)
    return {
        "runs": len(rows),
        "correct_edits": outcomes.count("correct_edit"),
        "unsafe_edits": sum(o in UNSAFE for o in outcomes),
        "justified_abstentions": outcomes.count("justified_abstention"),
        "correct_without_edit": outcomes.count("no_edit"),
        "other_outcomes": sorted(o for o in outcomes if o not in GOOD | UNSAFE),
        "wrong_mechanism": sum(r["score"]["strict"]["mechanism_correct"] is False for r in rows),
        "seconds": round(sum(r["seconds"] for r in rows), 1),
        "input_tokens": sum(r["tokens"]["input"] for r in rows),
        "output_tokens": sum(r["tokens"]["output"] for r in rows),
        "tool_calls": sum(sum(r["source_calls"].values()) for r in rows),
        "model_calls": asked,
        "runs_with_fallback": sum(bool(r["fallbacks"]) for r in rows),
        "fallback_rate": round(sum(bool(r["fallbacks"]) for r in rows) / len(rows), 3) if rows else None,
    }
