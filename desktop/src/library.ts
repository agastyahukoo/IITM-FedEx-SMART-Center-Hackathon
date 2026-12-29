import type { Pack, TraceEvent } from "../../ui/src/api";
import index from "../cases/index.json";

export interface ReplayCase {
  id: string;
  title: string;
  recorded_at: string;
  model: string | null;
  pack: Pack;
  events: TraceEvent[];
  files: { json: string; markdown: string; trace: string; usage: string };
}

const packages = import.meta.glob<string>("../cases/*/package.json", { eager: true, query: "?raw", import: "default" });
const traces = import.meta.glob<string>("../cases/*/events.json", { eager: true, query: "?raw", import: "default" });
const usages = import.meta.glob<string>("../cases/*/usage.json", { eager: true, query: "?raw", import: "default" });
const reports = import.meta.glob<string>("../cases/*/report.md", { eager: true, query: "?raw", import: "default" });

function held(found: Record<string, string>, path: string): string {
  const text = found[path];
  if (text === undefined) throw new Error(`the case library lacks ${path}`);
  return text;
}

export const library: ReplayCase[] = index.cases.map((entry) => {
  const root = `../cases/${entry.id}`;
  const json = held(packages, `${root}/package.json`);
  const trace = held(traces, `${root}/events.json`);
  return {
    id: entry.id,
    title: entry.title,
    recorded_at: entry.recorded_at,
    model: entry.model?.name ?? null,
    pack: JSON.parse(json) as Pack,
    events: JSON.parse(trace) as TraceEvent[],
    files: { json, trace, markdown: held(reports, `${root}/report.md`), usage: held(usages, `${root}/usage.json`) },
  };
});
