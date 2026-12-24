import { describe, expect, it } from "vitest";
import { gradeClass, isActive } from "./api";

describe("api helpers", () => {
  it("maps grades to styles", () => {
    expect(gradeClass("High")).toBe("grade-high");
    expect(gradeClass("Medium")).toBe("grade-medium");
    expect(gradeClass("Low")).toBe("grade-low");
  });

  it("treats queued and investigating incidents as active", () => {
    expect(isActive("queued")).toBe(true);
    expect(isActive("investigating")).toBe(true);
    expect(isActive("awaiting_review")).toBe(false);
  });
});
