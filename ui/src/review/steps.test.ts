import { describe as group, expect, it } from "vitest";
import { describe } from "./steps";

const event = (type: string, payload: Record<string, unknown>) => ({
  seq: 1,
  ts: "2026-12-14T09:30:00Z",
  stage: "investigate",
  type,
  payload,
});

group("steps in plain words", () => {
  it("names the source and counts its records", () => {
    const step = describe(
      event("read_completed", {
        capability: "runs.list",
        parameters: { resource: "stage_orders" },
        evidence_ids: ["E1", "E2"],
      }),
    );
    expect(step.text).toBe("runs.list on stage_orders returned 2 records");
    expect(step.evidence).toEqual(["E1", "E2"]);
  });
  it("says that an empty source was empty", () => {
    expect(describe(event("read_completed", { capability: "logs.query", outcome: "empty" })).text).toContain("empty");
  });
  it("warns about text that reads like an instruction", () => {
    const step = describe(
      event("suspicious_text", { detail: { fields: ["message"], reasons: ["addressed_to_ai"], handling: "isolated" } }),
    );
    expect(step.tone).toBe("warn");
    expect(step.text).toContain("addressed to ai");
  });
  it("shortens long evidence lists and survives unknown events", () => {
    const ids = Array.from({ length: 11 }, (_, n) => `E${n + 1}`);
    expect(describe(event("read_completed", { evidence_ids: ids })).evidence.at(-1)).toBe("and 3 more");
    expect(describe(event("something_new", {})).title).toBe("something new");
  });
});
