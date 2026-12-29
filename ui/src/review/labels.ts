import type { Attempt, Claim, Pack } from "../api";
import { lateness, pretty } from "./text";

const VERDICTS: Record<string, string> = {
  REAL: "Real incident",
  RECOVERED: "Real, now recovered",
  FALSE_ALARM: "False alarm",
  INCONCLUSIVE: "Not settled",
};

export const verdictName = (verdict: string) => VERDICTS[verdict] ?? pretty(verdict);

export interface Response {
  title: string;
  state: string;
  tone: string;
}

export function responseOf(advice: Pack["recommendation"]): Response {
  if (advice.status === "proposed_not_applied")
    return { title: advice.proposed_change ? "Proposed change" : "Proposed response", state: "Proposed, not applied", tone: "accent" };
  if (advice.withheld_reason) return { title: "Change withheld", state: "Withheld", tone: "warn" };
  return { title: "Assessment", state: "No change proposed", tone: "" };
}

export const delayOf = (observation: Pack["observation"]) => lateness(observation.lateness?.minutes_past_deadline) ?? "No missed deadline shown";

export const claimName = (claim: Pick<Claim, "status">) =>
  ({ established: "Shown by records", inferred: "Inferred", rejected: "Rejected" })[claim.status] ?? pretty(claim.status);

export type Mode = "rules" | "fallback" | "model";

export function modeOf(pack: Pack): Mode {
  if (pack.run_declaration.model_name === "disabled") return "rules";
  return (pack.ai_contribution?.roles ?? []).some((r) => r.status === "used") ? "model" : "fallback";
}

export const MODES: Record<Mode, { label: string; text: string }> = {
  rules: { label: "Rules only", text: "No model took part. Every result comes from fixed rules over the evidence." },
  fallback: { label: "Rules, after model fallback", text: "The model was asked, but none of its output was used. The rules produced every result." },
  model: { label: "Rules with a model", text: "The model helped within fixed limits. Rules checked everything it returned." },
};

const PURPOSES: Record<string, string> = {
  order_checks: "Choose which check runs first",
  separate_rivals: "Choose a read that separates two explanations",
  add_claims: "Add claims to the diagnosis",
  word_advice: "Add to the advice",
  weakest_premise: "Name the weakest condition of the advice",
  order_summary: "Order the summary",
};

export const purposeName = (purpose: string) => PURPOSES[purpose] ?? pretty(purpose);

export function choiceOf(attempt: Attempt): string {
  if (!attempt.model_choice) return attempt.fallback_reason ?? "No choice returned";
  return attempt.model_choice === attempt.default_choice ? "The same choice" : attempt.model_choice;
}
