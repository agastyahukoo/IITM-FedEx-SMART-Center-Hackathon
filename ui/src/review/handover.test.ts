import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import type { Pack } from "../api";
import { briefFor } from "./Brief";
import { handover } from "./handover";

const golden = JSON.parse(readFileSync(new URL("../../e2e/golden-package.json", import.meta.url), "utf8")) as Pack;
const text = (pack: Pack) => handover(pack, briefFor(pack), "https://tracer.test/#/i/1");

describe("the handover text", () => {
  it("holds what the next person needs and says that nothing was applied", () => {
    const said = text(golden);
    for (const part of [golden.observation.locations.first_failing_component!, "Impact: ", "Cause (High confidence): ", "Proposed, not applied: ", "Rehearsal: ", "Settle first: ", "Next time: ", "Decision: ", "https://tracer.test/#/i/1"])
      expect(said).toContain(part);
    expect(said).not.toMatch(/\bundefined\b|\bNaN\b|: null\b|\[object/);
    expect(said.split("\n").length).toBeLessThanOrEqual(9);
  });
  it("says so when no change is proposed", () => {
    const { prevention: _, ...rest } = golden;
    const held = { ...rest, recommendation: { ...golden.recommendation, status: "withheld_pending_evidence", rehearsal: null, withheld_reason: "the meaning is not proven" }, review: { ...golden.review, brief: null } };
    const said = text(held);
    expect(said).toContain("No change proposed: ");
    expect(said).toContain("Missing: the meaning is not proven.".replace("the meaning", "The meaning"));
    expect(said).not.toContain("Next time");
  });
});
