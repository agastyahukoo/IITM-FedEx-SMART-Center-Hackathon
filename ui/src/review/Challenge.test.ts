import { readFileSync } from "node:fs";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { Pack } from "../api";
import { briefFor } from "./brief";
import { ChallengeThisFix } from "./Challenge";
import { Overview } from "./Overview";
import { Proposal } from "./Proposal";

const golden = JSON.parse(readFileSync(new URL("../../e2e/golden-package.json", import.meta.url), "utf8")) as Pack;
const cites = (ids: string[]) => ids.join(" ");
const button = (pack: Pack) => renderToStaticMarkup(createElement(ChallengeThisFix, { pack, cites }));

describe("challenge this fix", () => {
  it("is offered for a change that can be weighed again", () => {
    expect(button(golden)).toContain("Challenge this fix</button>");
  });
  it("says why it cannot be offered", () => {
    const pack = { ...golden, challenge: { ...golden.challenge!, status: "unavailable" as const, scenarios: [], reason: "the time limit was reached" } };
    expect(button(pack)).toContain("not available: the time limit was reached.");
    expect(button(pack)).not.toContain("<button");
  });
  it("explains revisions that were made before it existed, and stays out of the way of an assessment", () => {
    const { challenge: _, ...older } = golden;
    expect(button(older)).toContain("before the comparison existed");
    expect(button({ ...older, recommendation: { ...golden.recommendation, status: "none" } })).toBe("");
  });
});

describe("the first screen of an older revision", () => {
  const older = JSON.parse(JSON.stringify(golden)) as Pack;
  delete older.review.brief;
  delete older.challenge;
  delete older.prevention;
  for (const name of ["exposure", "acceptance", "decision", "rehearsal"] as const) delete older.recommendation[name];

  it("is built from the parts it has", () => {
    const brief = briefFor(older);
    const page = renderToStaticMarkup(createElement(Overview, { pack: older, brief, cites, records: cites, show: () => {}, recordOpen: false, go: () => {} }));
    expect(brief.component).toBe(golden.review.brief?.component);
    expect(page).toContain("Strongest objection");
    expect(page).not.toContain("Open the deciding record");
  });
  it("still lists the affected components of its proposal", () => {
    const page = renderToStaticMarkup(createElement(Proposal, { pack: older, cites, go: () => undefined }));
    expect(page).toContain("Affected components");
    expect(page).not.toContain("Would receive the change");
  });
});
