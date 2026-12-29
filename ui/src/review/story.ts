import type { Pack } from "../api";

const MOST = 7;

export function storyOf(pack: Pack): { events: Pack["investigation"]["timeline"]; left: number } {
  const all = [...pack.investigation.timeline].sort((a, b) => a.time.localeCompare(b.time));
  const cited = new Set([
    ...pack.diagnosis.causal_links.flatMap((link) => link.supporting_ids),
    ...(pack.recommendation.proposed_change?.evidence_ids ?? []),
    ...pack.observation.trigger_evidence_ids,
  ]);
  const told = all.filter((event) => event.kind === "last_success" || event.evidence_ids.some((id) => cited.has(id)));
  const events = (told.length > 1 ? told : all).slice(-MOST);
  return { events, left: all.length - events.length };
}
