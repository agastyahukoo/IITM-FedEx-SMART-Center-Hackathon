import type { Evidence, Pack, ProposedChange } from "../../api";
import { behindCause } from "../cause";
import { asTitle, moment, pretty } from "../text";

export type Language = "sql" | "python" | "yaml" | "text";

export interface OpenFile {
  id: string;
  group: "code" | "records";
  name: string;
  path: string;
  revision: string | null;
  note: string;
  language: Language;
  text: string;
  firstLine: number;
  whole: boolean;
  total: number | null;
  failing: boolean;
}

const RECORDS = ["schema_snapshot", "data_contract", "warehouse_job", "deployment_event", "quota_usage"];
const LANGUAGES: [RegExp, Language][] = [
  [/\.(sql|ddl)$/i, "sql"],
  [/\.py$/i, "python"],
  [/\.(ya?ml|json|toml|cfg|ini|conf)$/i, "yaml"],
];

export const languageOf = (path: string): Language => LANGUAGES.find(([pattern]) => pattern.test(path))?.[1] ?? "text";

function plain(value: unknown): string {
  if (value === null || value === undefined) return "null";
  const said = String(value);
  return typeof value === "string" && (said === "" || /^[\s\-?:,[\]{}#&*!|>'"%@`]|: |\s$/.test(said)) ? JSON.stringify(said) : said;
}

export function asYaml(value: unknown, depth = 0): string {
  const pad = "  ".repeat(depth);
  if (Array.isArray(value))
    return value
      .map((item) => {
        if (item === null || typeof item !== "object") return `${pad}- ${plain(item)}`;
        const flat = Object.entries(item);
        if (flat.every(([, v]) => v === null || typeof v !== "object")) return `${pad}- { ${flat.map(([k, v]) => `${k}: ${plain(v)}`).join(", ")} }`;
        return `${pad}-\n${asYaml(item, depth + 1)}`;
      })
      .join("\n");
  if (value !== null && typeof value === "object")
    return Object.entries(value)
      .map(([key, item]) => {
        if (item === null || typeof item !== "object") return `${pad}${key}: ${plain(item)}`;
        if (!Object.keys(item).length) return `${pad}${key}: ${Array.isArray(item) ? "[]" : "{}"}`;
        return `${pad}${key}:\n${asYaml(item, depth + 1)}`;
      })
      .join("\n");
  return pad + plain(value);
}

function codeFile(e: Evidence, change: ProposedChange | null | undefined): OpenFile {
  const values = e.values ?? {};
  const lines = Object.entries((values.lines ?? {}) as Record<string, string>)
    .map(([n, text]) => [Number(n), String(text)] as const)
    .sort(([a], [b]) => a - b);
  const path = String(values.path ?? e.origin_key);
  const total = typeof values.line_count === "number" ? values.line_count : null;
  const whole = lines.every(([n], index) => n === index + 1) && (total === null || lines.length >= total);
  const failing = !change || change.revision === e.revision;
  return {
    id: e.evidence_id,
    group: "code",
    name: path.split("/").pop() ?? path,
    path: [values.repo, path].filter(Boolean).join(" / "),
    revision: e.revision,
    note: failing ? "Revision that failed" : "Earlier revision",
    language: languageOf(path),
    text: lines.map(([, text]) => text).join("\n"),
    firstLine: lines[0]?.[0] ?? 1,
    whole,
    total,
    failing,
  };
}

function recordFile(e: Evidence): OpenFile {
  const values = e.values ?? {};
  const subject = ["table", "contract_id", "job_id", "target", "resource", "name"].map((k) => values[k]).find((v) => typeof v === "string" && v);
  return {
    id: e.evidence_id,
    group: "records",
    name: asTitle(pretty(e.source_type)),
    path: [String(subject ?? e.origin_key), e.event_time ? moment(e.event_time).slice(5) : ""].filter(Boolean).join(", "),
    revision: e.revision,
    note: `${e.evidence_id}, read only`,
    language: "yaml",
    text: asYaml(values),
    firstLine: 1,
    whole: true,
    total: null,
    failing: false,
  };
}

export function filesOf(pack: Pack): OpenFile[] {
  const { recommendation: r, evidence, diagnosis } = pack;
  const change = r.proposed_change;
  const code = evidence.records
    .filter((e) => e.source_type === "repo_file")
    .map((e) => codeFile(e, change))
    .sort((a, b) => Number(b.failing) - Number(a.failing));
  const named = new Set([...(change?.evidence_ids ?? []), ...(r.rehearsal?.evidence_ids ?? []), ...r.evidence_ids, ...behindCause(diagnosis)]);
  const records = evidence.records.filter((e) => named.has(e.evidence_id) && RECORDS.includes(e.source_type)).map(recordFile);
  return [...code, ...records.sort((a, b) => a.name.localeCompare(b.name) || a.path.localeCompare(b.path))];
}

export function applied(text: string, diff: string): string | null {
  const lines = text.split("\n");
  const after: string[] = [];
  let at = 0;
  let inside = false;
  for (const line of diff.split("\n")) {
    const head = /^@@ -(\d+)(?:,(\d+))? \+/.exec(line);
    if (!head && !inside) continue;
    if (head) {
      inside = true;
      const start = Number(head[1]) - (head[2] === "0" ? 0 : 1);
      after.push(...lines.slice(at, start));
      at = start;
    } else if (line.startsWith("+")) after.push(line.slice(1));
    else {
      if (at >= lines.length || lines[at] !== line.slice(1)) return null;
      if (!line.startsWith("-")) after.push(lines[at] ?? "");
      at += 1;
    }
  }
  return [...after, ...lines.slice(at)].join("\n");
}

export function patchOf(path: string, before: string, after: string): string {
  const old = before.split("\n");
  const now = after.split("\n");
  let head = 0;
  while (head < old.length && head < now.length && old[head] === now[head]) head += 1;
  let tail = 0;
  while (tail < old.length - head && tail < now.length - head && old[old.length - 1 - tail] === now[now.length - 1 - tail]) tail += 1;
  if (head === old.length && head === now.length) return "";
  const from = Math.max(0, head - 3);
  const oldEnd = Math.min(old.length, old.length - tail + 3);
  const nowEnd = Math.min(now.length, now.length - tail + 3);
  const body = [
    ...old.slice(from, head).map((line) => " " + line),
    ...old.slice(head, old.length - tail).map((line) => "-" + line),
    ...now.slice(head, now.length - tail).map((line) => "+" + line),
    ...old.slice(old.length - tail, oldEnd).map((line) => " " + line),
  ];
  return [`--- a/${path}`, `+++ b/${path}`, `@@ -${from + 1},${oldEnd - from} +${from + 1},${nowEnd - from} @@`, ...body, ""].join("\n");
}
