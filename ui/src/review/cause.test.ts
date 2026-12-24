import { describe, expect, it } from "vitest";
import { behindCause } from "./cause";

const link = (statement: string, supporting_ids: string[]) => ({
  order: 1,
  claim_id: "C1",
  statement,
  status: "established",
  supporting_ids,
  counterevidence_ids: [],
  reversing_evidence: "",
});

describe("the records shown beside the root cause", () => {
  const late = link("the report is late", ["D1", "E2"]);
  const cause = link("The field was removed.", ["E31", "E33"]);
  const trigger = link("v2 was deployed.", ["E33", "E25"]);

  it("are those of the links that the cause is told with", () => {
    const shown = behindCause({
      causal_links: [late, cause, trigger],
      root_cause_statement: "The field was removed. v2 was deployed.",
    });
    expect(shown).toEqual(["E31", "E33", "E25"]);
  });

  it("are those of the whole chain when no cause is established", () => {
    expect(behindCause({ causal_links: [late], root_cause_statement: "No cause is established." })).toEqual([
      "D1",
      "E2",
    ]);
  });
});
