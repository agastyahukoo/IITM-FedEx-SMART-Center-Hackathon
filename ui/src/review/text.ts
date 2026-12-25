import type { Challenge, Scenario } from "../api";

export const pretty = (s: string) => s.replaceAll("_", " ");

/** Times inside sentences are kept as recorded and only shortened for reading. */
export const readable = (s: string) => s.replace(/(\d{4}-\d\d-\d\d)T(\d\d:\d\d)(?::\d\d(?:\.\d+)?)?(?:Z|\+00:00)/g, "$1 $2 UTC");

/** A finding as a sentence of its own. Names keep their case. */
export const asSentence = (s: string) => {
  const text = readable(s).trim();
  const first = /^[a-z]+(?=[\s,.]|$)/.test(text) ? text.charAt(0).toUpperCase() + text.slice(1) : text;
  return /[.!?”]$/.test(first) ? first : first + ".";
};

export const ROLES: Record<Scenario["role"], string> = {
  change_proof: "The change rests on it",
  diagnosis_proof: "The diagnosis rests on it",
  control: "It should not matter",
};

export const DIAGNOSIS: Record<Scenario["diagnosis"], string> = {
  cause_supported: "Cause supported",
  cause_needs_evidence: "Cause needs more evidence",
  outside_scope: "Incident could not be examined",
};

export const PROPOSAL: Record<Scenario["proposal"], string> = {
  still_supported: "Change still proposed",
  withheld: "Change withheld",
  cannot_assess: "Change could not be assessed",
};

/** Questions that only fell away because an earlier one could no longer be answered. */
export function settled(scenario: Scenario) {
  const reached = scenario.changed_premises.filter((p) => p.needed || p.after === "contradicted");
  const shown = reached.length ? reached : scenario.changed_premises.slice(0, 1);
  return { shown, others: scenario.changed_premises.length - shown.length };
}

export function heldConditions(challenge: Challenge, scenario: Scenario) {
  const lost = scenario.changed_premises.filter((p) => p.before === "supported" && p.after !== "supported").length;
  return { before: challenge.premises_checked, lost };
}
