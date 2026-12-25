import type { Brief, Pack } from "../api";
import { asSentence, pretty, readable } from "./text";
import { sooner } from "./sooner";

/** The incident in a few plain lines, for a chat or a ticket. It says what is known and what nobody has decided. */
export function handover(pack: Pack, brief: Brief, link: string): string {
  const { observation: o, recommendation: r, review } = pack;
  const failed = o.locations.first_failing_time;
  const line = (label: string, text: string) => `${label}: ${asSentence(readable(text))}`;
  return [
    `${o.severity.level} · ${brief.component}${failed ? `, failed first at ${readable(failed)}` : ""}`,
    line("Impact", brief.consequence.text),
    line(`Cause (${brief.cause_confidence} confidence)`, brief.cause),
    line(brief.proposed ? "Proposed, not applied" : "No change proposed", brief.response),
    r.rehearsal?.steps.length ? line("Rehearsal", r.rehearsal.summary) : "",
    brief.blocker ? line(brief.proposed ? "Settle first" : "Missing", brief.blocker.text) : "",
    pack.prevention ? line("Next time", `${sooner(pack.prevention)}. ${pack.prevention.rule}`) : "",
    line("Decision", review.outcome ?? pretty(review.decision_state)),
    link,
  ]
    .filter(Boolean)
    .join("\n");
}
