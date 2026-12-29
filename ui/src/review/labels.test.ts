import { describe, expect, it } from "vitest";
import type { Attempt, Pack } from "../api";
import { choiceOf, delayOf, modeOf, responseOf } from "./labels";

const run = (model: string, statuses: string[]) => ({ run_declaration: { model_name: model }, ai_contribution: { roles: statuses.map((status) => ({ status })) } }) as unknown as Pack;
const advice = (over: object) => ({ status: "none", withheld_reason: null, proposed_change: null, ...over }) as Pack["recommendation"];
const attempt = (over: object) => ({ model_choice: null, default_choice: "runs.list on a", fallback_reason: null, ...over }) as Attempt;

describe("how a run was reasoned", () => {
  it("separates rules only, a fallback and a used model", () => {
    expect(modeOf(run("disabled", ["disabled"]))).toBe("rules");
    expect(modeOf(run("qwen", ["unavailable", "rejected"]))).toBe("fallback");
    expect(modeOf(run("qwen", ["rejected", "used"]))).toBe("model");
  });
});

describe("the state of the advice", () => {
  it("never calls withheld advice a proposal", () => {
    expect(responseOf(advice({ status: "withheld_pending_evidence", withheld_reason: "two definitions differ" })).state).toBe("Withheld");
    expect(responseOf(advice({ status: "proposed_not_applied" })).state).toBe("Proposed, not applied");
    expect(responseOf(advice({})).state).toBe("No change proposed");
  });
});

describe("what the model chose", () => {
  it("says when it agreed with the rules", () => {
    expect(choiceOf(attempt({ model_choice: "runs.list on a" }))).toBe("The same choice");
    expect(choiceOf(attempt({ model_choice: "logs.query on b" }))).toBe("logs.query on b");
  });
  it("shows the reason when nothing came back", () => {
    expect(choiceOf(attempt({ fallback_reason: "inference unavailable" }))).toBe("inference unavailable");
  });
});

describe("the delay", () => {
  it("is only shown when a deadline was missed", () => {
    expect(delayOf({ lateness: { minutes_past_deadline: 75 } } as Pack["observation"])).toBe("1 h 15 min late");
    expect(delayOf({ lateness: {} } as Pack["observation"])).toBe("No missed deadline shown");
  });
});
