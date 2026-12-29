import type { TraceEvent } from "../api";

export const STAGES = [
  { id: "observe", label: "Observe", text: "What fired, and is it real" },
  { id: "investigate", label: "Investigate", text: "Read the sources" },
  { id: "diagnose", label: "Diagnose", text: "Test the explanations" },
  { id: "recommend", label: "Recommend", text: "Check a safe response" },
  { id: "prepare", label: "Prepare", text: "Write the decision package" },
] as const;

export interface Tally {
  stage: number;
  reads: number;
  records: number;
  open: number;
  question: string;
  blocked: string[];
  fallbacks: string[];
}

const text = (value: unknown) => (typeof value === "string" ? value : "");
const inner = (value: unknown) => (value && typeof value === "object" ? (value as Record<string, unknown>) : {});

export function tally(events: TraceEvent[]): Tally {
  const records = new Set<string>();
  const open = new Set<string>();
  const found: Tally = { stage: 0, reads: 0, records: 0, open: 0, question: "", blocked: [], fallbacks: [] };
  for (const { type, stage, payload: p } of events) {
    found.stage = Math.max(found.stage, STAGES.findIndex((s) => s.id === stage));
    if (type === "read_completed") {
      found.reads += 1;
      if (Array.isArray(p.evidence_ids)) p.evidence_ids.forEach((id) => records.add(String(id)));
    }
    if (type === "check_selected" && text(p.question)) found.question = text(p.question);
    if (type === "hypothesis_opened") open.add(text(p.hypothesis_id));
    if (type === "hypothesis_updated" && ["rejected", "closed"].includes(text(p.outcome))) open.delete(text(p.hypothesis_id));
    if (type === "read_denied") found.blocked.push([text(p.capability), text(inner(p.parameters).resource)].filter(Boolean).join(" on "));
    if (type === "degraded") found.fallbacks.push(text(inner(p.detail).reason) || "a part was not available");
  }
  return { ...found, records: records.size, open: open.size, blocked: [...new Set(found.blocked)], fallbacks: [...new Set(found.fallbacks)] };
}
