import { describe, expect, it } from "vitest";
import { ApiError } from "../api";
import { signInProblem, signInReason, startAddress } from "./signInText";

describe("the single sign-on address", () => {
  it("keeps a shared incident link and nothing else", () => {
    const start = "/api/v1/auth/sso/start";
    expect(startAddress("#/incidents/INC-01ABC")).toBe(start + "?incident=INC-01ABC");
    expect(startAddress("#/incidents/../admin")).toBe(start);
    expect(startAddress("#//evil.example")).toBe(start);
    expect(startAddress("")).toBe(start);
  });
});

describe("sign-in messages", () => {
  it("explains each way single sign-on can end", () => {
    expect(signInReason("/")).toBeUndefined();
    expect(signInReason("/incidents/unknown")).toBeUndefined();
    expect(signInReason("/sign-in/unknown")).toContain("no Tracer account");
    expect(signInReason("/sign-in/disabled")).toContain("disabled");
  });

  it("never repeats an unrecognised reason from the address bar", () => {
    expect(signInReason("/sign-in/constructor")).toBe(signInReason("/sign-in/refused"));
    expect(signInReason("/sign-in/invented")).toBe(signInReason("/sign-in/refused"));
  });

  it("tells a refused password apart from a wrong one", () => {
    expect(signInProblem(new ApiError(403, null))).toContain("single sign-on");
    expect(signInProblem(new ApiError(401, null))).toContain("did not match");
  });
});
