import { describe, expect, it } from "vitest";
import { rowStatus } from "./status";

const row = { status: "awaiting_review", stage: null, review_status: "pending", review_subject: null };

describe("the status of a queue row", () => {
  it("names the stage while the investigation runs", () => {
    expect(rowStatus({ ...row, status: "investigating", stage: "diagnose", review_status: "none" })).toEqual({ label: "Investigating · diagnose", tone: "accent" });
    expect(rowStatus({ ...row, status: "queued", review_status: "none" }).label).toBe("Queued");
  });
  it("separates an accepted assessment from an approved recommendation", () => {
    expect(rowStatus({ ...row, review_status: "approve", review_subject: "assessment" }).label).toBe("Assessment accepted");
    expect(rowStatus({ ...row, review_status: "approve", review_subject: "recommendation" }).label).toBe("Recommendation approved");
  });
  it("shows a failed run before its review state", () => {
    expect(rowStatus({ ...row, status: "failed", review_status: "none" }).tone).toBe("bad");
  });
  it("asks for attention only while a decision is open", () => {
    expect(rowStatus(row).tone).toBe("warn");
    expect(rowStatus({ ...row, review_status: "reject" }).tone).toBe("");
  });
});
