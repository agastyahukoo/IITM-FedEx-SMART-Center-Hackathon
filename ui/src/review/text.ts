import type { Challenge, Scenario } from "../api";

export const pretty = (s: string) => s.replaceAll("_", " ");

export const asTitle = (s: string) => pretty(s).replace(/^[a-z]/, (first) => first.toUpperCase());

export const readable = (s: string) => s.replace(/\[('[^']*'(?:, '[^']*')*)\]/g, (_, names: string) => names.replaceAll("'", "")).replace(/(\d{4}-\d\d-\d\d)T(\d\d:\d\d)(?::\d\d(?:\.\d+)?)?(?:Z|\+00:00)/g, "$1 $2 UTC");

export const asSentence = (s: string) => {
  const text = readable(s).trim();
  const first = /^[a-z]+(?=[\s,.:]|$)/.test(text) ? text.charAt(0).toUpperCase() + text.slice(1) : text;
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

export function settled(scenario: Scenario) {
  const reached = scenario.changed_premises.filter((p) => p.needed || p.after === "contradicted");
  const shown = reached.length ? reached : scenario.changed_premises.slice(0, 1);
  return { shown, others: scenario.changed_premises.length - shown.length };
}

export function heldConditions(challenge: Challenge, scenario: Scenario) {
  const lost = scenario.changed_premises.filter((p) => p.before === "supported" && p.after !== "supported").length;
  return { before: challenge.premises_checked, lost };
}

export const moment = (iso?: string | null) => (iso ? new Date(iso).toISOString().slice(0, 16).replace("T", " ") : "–");

export function lateness(minutes: number | undefined): string | null {
  if (minutes === undefined || minutes <= 0) return null;
  const hours = Math.floor(minutes / 60);
  const rest = Math.round(minutes % 60);
  return hours ? `${hours} h${rest ? ` ${rest} min` : ""} late` : `${rest} min late`;
}

export function fieldsOf(excerpt: string): [string, string][] | null {
  const parts = excerpt.split(/; (?=[A-Za-z_][\w.]*: )/);
  const pairs = parts.map((part) => /^([A-Za-z_][\w.]*): ([\s\S]*)$/.exec(part));
  if (pairs.length < 3 || pairs.some((pair) => !pair)) return null;
  return pairs.map((pair) => [pair?.[1] ?? "", pair?.[2] ?? ""]);
}
