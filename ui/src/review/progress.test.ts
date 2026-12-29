import { describe, expect, it } from "vitest";
import type { TraceEvent } from "../api";
import { tally } from "./progress";

const event = (type: string, payload: Record<string, unknown> = {}, stage = "investigate"): TraceEvent => ({ seq: 1, ts: "2026-12-14T09:30:00Z", stage, type, payload });

describe("what a running investigation shows", () => {
  it("counts reads and distinct records", () => {
    const seen = tally([event("read_completed", { evidence_ids: ["E1", "E2"] }), event("read_completed", { evidence_ids: ["E2"] })]);
    expect([seen.reads, seen.records]).toEqual([2, 2]);
  });
  it("counts explanations until they are ruled out", () => {
    const opened = [event("hypothesis_opened", { hypothesis_id: "H1" }), event("hypothesis_opened", { hypothesis_id: "H2" })];
    expect(tally([...opened, event("hypothesis_updated", { hypothesis_id: "H1", outcome: "rejected" })]).open).toBe(1);
  });
  it("names refused sources and fallbacks once", () => {
    const denied = event("read_denied", { capability: "logs.query", parameters: { resource: "billing" } });
    const seen = tally([denied, denied, event("degraded", { detail: { reason: "inference unavailable" } })]);
    expect(seen.blocked).toEqual(["logs.query on billing"]);
    expect(seen.fallbacks).toEqual(["inference unavailable"]);
  });
  it("keeps the furthest stage when the agent looks again", () => {
    expect(tally([event("stage_started", {}, "diagnose"), event("loop_return", {}, "investigate")]).stage).toBe(2);
  });
  it("starts from nothing", () => {
    expect(tally([])).toEqual({ stage: 0, reads: 0, records: 0, open: 0, question: "", blocked: [], fallbacks: [] });
  });
});
