import { describe, expect, it } from "vitest";
import type { Challenge, Scenario } from "../api";
import { asSentence, heldConditions, readable, settled } from "./text";

const premise = (premise_id: string, after: string, needed: string | null) => ({
  premise_id,
  question: `${premise_id}?`,
  before: "supported",
  after,
  finding: "",
  needed,
  evidence_ids: [],
});
const scenario = (changed_premises: Scenario["changed_premises"]) => ({ changed_premises }) as Scenario;

describe("a scenario in the challenge panel", () => {
  it("names the condition that gave way and counts those that only followed it", () => {
    const found = settled(scenario([premise("contract", "unknown", "the contract"), premise("unit", "unknown", null), premise("scale", "unknown", null)]));
    expect(found.shown.map((p) => p.premise_id)).toEqual(["contract"]);
    expect(found.others).toBe(2);
  });
  it("shows a contradiction even when nothing more can be read", () => {
    expect(settled(scenario([premise("unit", "contradicted", null)])).others).toBe(0);
  });
  it("counts only conditions that held before", () => {
    const already = { ...premise("owner", "unknown", null), before: "unknown" };
    const held = heldConditions({ premises_checked: 9 } as Challenge, scenario([premise("contract", "unknown", null), already]));
    expect(held).toEqual({ before: 9, lost: 1 });
  });
});

describe("times inside a sentence", () => {
  it("are shortened and keep their zone", () => {
    expect(readable("ended at 2026-12-14T09:02:05Z, then 2026-12-14T09:03:00+00:00.")).toBe(
      "ended at 2026-12-14 09:02 UTC, then 2026-12-14 09:03 UTC.",
    );
  });
  it("open a finding as a sentence without changing a name", () => {
    expect(asSentence("no later change is on record")).toBe("No later change is on record.");
    expect(asSentence("net_cents was removed.")).toBe("net_cents was removed.");
  });
  it("leave other offsets alone", () => {
    expect(readable("2026-12-14T09:02:05+05:30")).toBe("2026-12-14T09:02:05+05:30");
  });
});
