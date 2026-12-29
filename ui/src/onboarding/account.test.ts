import { describe, expect, it } from "vitest";
import { accountProblem } from "./account";

describe("a new account", () => {
  it("accepts what the server accepts", () => {
    expect(accountProblem("owner", "correct horse 9", "correct horse 9")).toBeNull();
    expect(accountProblem("a.b-c_1", "correct horse 9", "correct horse 9")).toBeNull();
  });
  it("names the first thing to correct", () => {
    expect(accountProblem("Owner", "correct horse 9", "correct horse 9")).toMatch(/lowercase/);
    expect(accountProblem("owner", "short", "short")).toMatch(/10 characters/);
    expect(accountProblem("owner", "the OWNER of it", "the OWNER of it")).toMatch(/username/);
    expect(accountProblem("owner", "correct horse 9", "correct horse 8")).toMatch(/do not match/);
  });
});
