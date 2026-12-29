import { createHash } from "node:crypto";
import { existsSync, readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const FILES = ["events.json", "package.json", "report.md", "usage.json"];
const LIMIT = 3_000_000;
const SECRETS = [
  ["private key", /-----BEGIN [A-Z ]*PRIVATE KEY-----/],
  ["cloud key", /\b(?:AKIA|ASIA)[0-9A-Z]{16}\b|\bAIza[0-9A-Za-z_-]{35}\b/],
  ["access token", /\b(?:gh[pousr]_[0-9A-Za-z]{30,}|xox[abprs]-[0-9A-Za-z-]{10,}|(?:sk|tk|rk)_live_[0-9A-Za-z]{10,}|sk-[0-9A-Za-z_-]{20,})/],
  ["signed token", /\beyJ[0-9A-Za-z_-]{10,}\.eyJ[0-9A-Za-z_-]{10,}\./],
  ["bearer header", /\bbearer\s+[0-9A-Za-z._~+/-]{16,}/i],
  ["password", /\b(?:password|passwd|pwd|secret|api[_-]?key)["']?\s*[:=]\s*["']?(?!\[|<|null|\*)[^\s"',}\\]{6,}/i],
  ["connection string", /\b[a-z]+:\/\/[^\s/:@"]+:[^\s/@"]+@/i],
  ["email address", /\b[\w.+-]+@(?!example\.(?:com|org|net)\b)[\w-]+\.[a-z]{2,}\b/i],
  ["local path", /(?:\/home\/|\/root\/|\/Users\/|[A-Z]:\\\\Users\\\\)/],
  ["markup", /<\s*\/?\s*(?:script|iframe|object|embed|img|svg|link|meta|style|form)\b/i],
  ["handler", /\bjavascript:/i],
];
const DIFF = /@@ -\d+(?:,\d+)? \+\d+/;

const sha = (text) => createHash("sha256").update(text).digest("hex");
const list = (value) => (Array.isArray(value) ? value : []);

function known(pack) {
  return new Set([
    ...pack.evidence.records.map((r) => r.evidence_id),
    ...pack.evidence.derivations.map((d) => d.derivation_id),
    ...pack.diagnosis.claims.map((c) => c.claim_id),
    ...pack.investigation.hypotheses.map((h) => h.hypothesis_id),
  ]);
}

function cited(value, found = []) {
  if (Array.isArray(value)) value.forEach((v) => cited(v, found));
  else if (value && typeof value === "object")
    for (const [key, inner] of Object.entries(value)) {
      if (/(?:^|_)(?:evidence|supporting|conflicting|counterevidence|derivation|result|remaining)_ids$|^cites$|^evidence_(?:for|against)$/.test(key))
        for (const id of list(inner)) found.push([key, id]);
      else cited(inner, found);
    }
  return found;
}

function problemsOf(entry, texts) {
  const found = [];
  const say = (what) => found.push(`${entry.id}: ${what}`);
  for (const [name, text] of Object.entries(texts)) {
    if (entry.sha256?.[name] !== sha(text)) say(`${name} does not match its recorded hash`);
    if (text.length > LIMIT) say(`${name} is larger than ${LIMIT} bytes`);
    for (const [kind, pattern] of SECRETS) if (pattern.test(text)) say(`${name} holds what looks like a ${kind}`);
  }
  let pack, events;
  try {
    pack = JSON.parse(texts["package.json"]);
    events = JSON.parse(texts["events.json"]);
    JSON.parse(texts["usage.json"]);
  } catch (error) {
    say(`not valid JSON: ${error.message}`);
    return found;
  }
  if (pack.schema_version !== entry.schema_version) say("the schema version differs from the index");
  if (pack.identity.run_id !== entry.run_id) say("the run differs from the index");
  if (!list(events).length || events.some((e, n) => n && e.seq <= events[n - 1].seq)) say("the trace is empty or out of order");
  const ids = known(pack);
  for (const [key, id] of cited(pack)) if (!ids.has(id)) say(`${key} cites ${id}, which the package does not hold`);
  if (!pack.diagnosis.causal_links.every((l) => list(l.supporting_ids).length)) say("a causal link cites no evidence");
  const { recommendation: advice, review, run_declaration: run } = pack;
  const change = advice.proposed_change;
  const outcome = advice.decision?.outcome;
  if (advice.status === "proposed_not_applied" && outcome === "withheld") say("the advice is proposed, but its decision is withheld");
  if (advice.status !== "proposed_not_applied" && (change || advice.before_after)) say("advice that is not proposed still holds an edit");
  if (advice.status === "withheld_pending_evidence") {
    if (outcome !== "withheld") say("the advice is withheld, but its decision is not");
    if (!advice.withheld_reason || !list(advice.prerequisites).length) say("withheld advice does not say what is missing");
    if (DIFF.test(JSON.stringify(advice)) || DIFF.test(texts["report.md"])) say("withheld advice still shows a diff");
  }
  if (change?.diff && !DIFF.test(change.diff) && change.kind === "code_patch") say("the proposed edit has no diff");
  if (review.decision_state !== "awaiting_review") say("the package already holds a decision");
  const used = run.model_name !== "disabled";
  if (used !== Boolean(entry.model)) say("the index and the package disagree on the model");
  if (entry.model && (entry.model.name !== run.model_name || entry.model.digest !== run.model_digest)) say("the model differs from the index");
  if (entry.status !== advice.status) say("the status differs from the index");
  return found;
}

export function verify(root) {
  const path = join(root, "index.json");
  if (!existsSync(path)) return [`${path} is missing`];
  const index = JSON.parse(readFileSync(path, "utf8"));
  const found = [];
  if (index.schema !== "tracer-replay/1") found.push("the library has an unknown schema");
  if (!/^[0-9a-f]{40}$/.test(index.source_commit ?? "")) found.push("the library names no source commit");
  if (index.synthetic !== true) found.push("the library is not declared synthetic");
  const names = index.cases.map((c) => c.id);
  const held = readdirSync(root, { withFileTypes: true });
  for (const item of held) if (item.name !== "index.json" && !(item.isDirectory() && names.includes(item.name))) found.push(`${item.name} is not in the index`);
  if (new Set(names).size !== names.length || !names.length) found.push("the case ids are missing or repeated");
  for (const entry of index.cases) {
    const folder = join(root, entry.id);
    const files = existsSync(folder) ? readdirSync(folder).sort() : [];
    if (files.join() !== FILES.join()) {
      found.push(`${entry.id}: expected ${FILES.join(", ")}; found ${files.join(", ") || "nothing"}`);
      continue;
    }
    found.push(...problemsOf(entry, Object.fromEntries(FILES.map((f) => [f, readFileSync(join(folder, f), "utf8")]))));
  }
  return found;
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const root = process.argv[2] ?? fileURLToPath(new URL("../cases", import.meta.url));
  const found = verify(root);
  if (found.length) {
    console.error(`The case library was refused:\n${found.map((f) => `  ${f}`).join("\n")}`);
    process.exit(1);
  }
  const { cases } = JSON.parse(readFileSync(join(root, "index.json"), "utf8"));
  console.log(`${cases.length} cases verified: ${cases.map((c) => c.title).join(", ")}`);
}
