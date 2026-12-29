import { describe, expect, it } from "vitest";
import { incidentAt, sectionPath, SECTIONS, startToken } from "./routes";

describe("incident addresses", () => {
  it("opens the overview for an address without a section", () => {
    expect(incidentAt("/incidents/inc_01ABC-x")).toEqual({ id: "inc_01ABC-x", section: "overview" });
  });
  it("round-trips every section", () => {
    for (const { id } of SECTIONS) expect(incidentAt(sectionPath("inc_1", id).slice(1))).toEqual({ id: "inc_1", section: id });
  });
  it("falls back to the overview for an unknown section and rejects other pages", () => {
    expect(incidentAt("/incidents/inc_1/nothing")?.section).toBe("overview");
    expect(incidentAt("/incidents/")).toBeNull();
    expect(incidentAt("/models")).toBeNull();
  });
});

describe("the address of the first start", () => {
  it("carries a token and nothing else", () => {
    const token = "abcdefghij_-0123456789";
    expect(startToken(`/start/${token}`)).toBe(token);
    for (const route of ["/start/", "/start/short", `/start/${token}/more`, `/start/${token}?x`, `/start/${"a".repeat(201)}`, "/"]) expect(startToken(route)).toBeNull();
  });
});
