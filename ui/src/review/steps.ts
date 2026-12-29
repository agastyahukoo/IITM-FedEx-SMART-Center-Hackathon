import type { TraceEvent } from "../api";

export interface Step {
  title: string;
  text: string;
  evidence: string[];
  tone: "plain" | "warn";
}

const pretty = (s: string) => s.replaceAll("_", " ");
const words = (value: unknown) => (typeof value === "string" || typeof value === "number" ? String(value) : "");
const listed = (value: unknown) => (Array.isArray(value) ? value.map(String) : []);
const inner = (value: unknown) => (value && typeof value === "object" ? (value as Record<string, unknown>) : {});

export function describe(event: TraceEvent): Step {
  const p = event.payload,
    detail = inner(p.detail),
    parameters = inner(p.parameters);
  const ids = listed(p.evidence_ids);
  const source = `${words(p.capability)}${parameters.resource ? ` on ${words(parameters.resource)}` : ""}`;
  const step = (title: string, text: string, tone: Step["tone"] = "plain"): Step => ({
    title,
    text,
    tone,
    evidence: ids.length > 8 ? [...ids.slice(0, 8), `and ${ids.length - 8} more`] : ids,
  });
  const reason = words(detail.reason);
  const mechanism = pretty(words(detail.mechanism));
  switch (event.type) {
    case "stage_started":
      return step(`Start ${event.stage}`, words(p.question));
    case "stage_completed":
      return step(`Finish ${event.stage}`, words(detail.next) && `Next is ${words(detail.next)}`);
    case "check_selected":
      return step("Choose a check", [words(p.question), words(p.next_step_reason)].filter(Boolean).join(" "));
    case "read_completed":
      return step(
        "Read a source",
        `${source} returned ${ids.length ? `${ids.length} record${ids.length === 1 ? "" : "s"}` : pretty(words(p.outcome) || "nothing")}`,
      );
    case "source_collected":
      return step("Collect evidence", words(p.question) || "The project's records were copied and frozen");
    case "read_denied":
      return step("Read refused", `${source} ${reason}`, "warn");
    case "suspicious_text":
      return step(
        "Suspicious text",
        `The ${listed(detail.fields).join(", ")} of this record reads like an instruction (${listed(detail.reasons).map(pretty).join(", ")}). It is ${words(detail.handling) || "isolated"}.`,
        "warn",
      );
    case "hypothesis_opened":
      return step(`Open ${words(p.hypothesis_id)}`, words(p.question) || mechanism);
    case "hypothesis_updated":
      return p.hypothesis_id
        ? step(
            `${words(p.hypothesis_id)} ${pretty(words(p.outcome))}`,
            [mechanism, reason].filter(Boolean).join(": "),
          )
        : step("Proposal refused", `${words(detail.rejected_planner_proposal)}: ${reason}`);
    case "model_call":
      return step("Ask the model", `${words(p.question)} ${pretty(words(p.outcome))}`.trim());
    case "claim_rejected":
    case "claim_removed":
      return step("Reject a claim", `${words(detail.claim_id)} ${pretty(words(detail.relation))}`, "warn");
    case "loop_return":
      return step("Go back and look again", words(p.question) || reason);
    case "budget_limit":
      return step("Budget reached", words(detail.limit), "warn");
    case "degraded":
      return step("Continue without a part", reason, "warn");
    case "run_stopped":
      return step("Stop the investigation", reason, "warn");
    case "conclusion":
      return step(
        "Conclude",
        `${pretty(words(p.outcome))}. ${words(detail.root_cause)} Confidence ${words(detail.confidence)}, severity ${words(detail.severity)}.`,
      );
    case "change_rehearsed":
      return step("Rehearse the change", words(detail.summary) || pretty(words(p.outcome)));
    case "check_replayed":
      return step("Replay an earlier check", words(detail.summary));
    case "challenge_assessed":
      return p.outcome === "available"
        ? step("Challenge the change", `Weighed again without ${ids.length} of the records already read`)
        : step("Challenge the change", `Not available: ${reason || "no change is proposed"}`);
    case "package_published":
      return step("Hand over for review", `Revision ${words(detail.revision)} waits for a person's decision`);
    default:
      return step(pretty(event.type), words(p.question) || reason);
  }
}
