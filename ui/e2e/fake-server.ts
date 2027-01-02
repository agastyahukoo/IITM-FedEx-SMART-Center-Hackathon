import { createServer, type IncomingMessage, type Server, type ServerResponse } from "node:http";
import { readFileSync } from "node:fs";
import { readFile } from "node:fs/promises";
import { dirname, extname, join, normalize } from "node:path";
import { fileURLToPath } from "node:url";

const GOLDEN = JSON.parse(readFileSync(join(dirname(fileURLToPath(import.meta.url)), "golden-package.json"), "utf8")) as {
  identity: { incident_id: string };
  fingerprint: string;
  review: Record<string, unknown> & { subject: { kind: string } };
  run_declaration: Record<string, unknown>;
  ai_contribution: { roles: { role: string; status: string; decision: Record<string, unknown> }[] };
};
const OUTCOMES: Record<string, [string, string]> = {
  approve: ["approved", "Recommendation approved"],
  reject: ["rejected", "Recommendation rejected"],
  request_more: ["more_requested", "More evidence requested"],
};

const ATTEMPT = {
  number: 1, purpose: "order_checks", status: "used", trigger: null, trigger_evidence: [], default_choice: "warehouse job of the failing run", model_choice: "schema history of zephyr_raw_orders",
  rule_rank: 2, rival: null, cited_evidence: ["E20"], disproved_by: null, returned_evidence: ["E33", "E34"], verdict: "the check was allowed", consequence: "The schema history was read before the warehouse job.",
  rejected: [], fallback_reason: null, latency_s: 14.2, calls: 1, input_tokens: 2104, output_tokens: 96,
};

function modelledPackage() {
  const copy = structuredClone(GOLDEN);
  copy.run_declaration["model_name"] = "qwen3:8b-q4_K_M";
  const planner = copy.ai_contribution.roles.find((role) => role.role === "planner");
  if (!planner) throw new Error("the package has no planner");
  planner.status = "used";
  planner.decision["attempts"] = [
    ATTEMPT,
    { ...ATTEMPT, number: 2, purpose: "separate_rivals", status: "rejected", trigger: "two explanations were still open", trigger_evidence: ["E31"], model_choice: null, returned_evidence: [], cited_evidence: [], verdict: null, consequence: "none", rejected: ["the named check was not on the list"], fallback_reason: "the answer named a check that was not offered" },
  ];
  return copy;
}

const BUNDLES = [
  { bundle_handle: "golden", label: "Renamed field, documented", environment: "production", alert_rule: "dashboard_freshness", alert_asset: "zephyr-sales-dashboard" },
  { bundle_handle: "quota", label: "Warehouse quota reached", environment: "production", alert_rule: "task_failed", alert_asset: "zephyr_publish_orders" },
];

const step = (seq: number, type: string, payload: Record<string, unknown>) => ({ seq, ts: `2026-12-14T09:30:0${seq}Z`, stage: "investigate", type, payload });
const STEPS = [
  step(1, "check_selected", { question: "What ran last?", capability: "runs.list" }),
  step(2, "read_completed", { capability: "runs.list", parameters: { resource: "stage_orders" }, evidence_ids: ["E1", "E2"], outcome: "ok" }),
  step(3, "suspicious_text", { evidence_ids: ["E2"], outcome: "isolated", detail: { fields: ["message"], reasons: ["addressed_to_ai"], handling: "kept as quoted evidence" } }),
  step(4, "hypothesis_updated", { hypothesis_id: "H1", outcome: "rejected", detail: { mechanism: "late_data", reason: "the input had arrived" } }),
];

interface Options {
  inbox: boolean;
  locked: boolean;
  takenByOther: boolean;
  modelled: boolean;
  offline: boolean;
  failVerification: boolean;
  failDownload: boolean;
  noGpu: boolean;
  smallDisk: boolean;
  hardwareDelayMs: number;
  demoHint: boolean;
  sso?: "sso" | "both";
  ssoRefused?: string;
  defaultAdmin: boolean;
  noEngine: boolean;
  stoppedEngine: boolean;
  noAgents: boolean;
  lateRequests: number;
  connected: string[];
  online: { name: string; provider: string } | null;
  setupToken: string | null;
  installed: string[];
  verified: string[];
  completed: boolean;
  active: string | null;
}

interface Entry {
  id: string;
  name: string;
  display: string;
  family: string;
  vendor: string;
  parameters_b: number;
  quantisation: string;
  size_gb: number;
  licence: string;
  verdict: "gpu" | "cpu" | "wont_fit";
  quality: number;
}

const CATALOGUE: Entry[] = [
  { id: "qwen3-8b", name: "qwen3:8b-q4_K_M", display: "Qwen3 8B", family: "Qwen", vendor: "Alibaba Cloud", parameters_b: 8.2, quantisation: "Q4_K_M", size_gb: 5.2, licence: "Apache-2.0", verdict: "gpu", quality: 8 },
  { id: "qwen3-4b", name: "qwen3:4b-q4_K_M", display: "Qwen3 4B", family: "Qwen", vendor: "Alibaba Cloud", parameters_b: 4, quantisation: "Q4_K_M", size_gb: 2.5, licence: "Apache-2.0", verdict: "gpu", quality: 6 },
  { id: "qwen3-14b", name: "qwen3:14b-q4_K_M", display: "Qwen3 14B", family: "Qwen", vendor: "Alibaba Cloud", parameters_b: 14.8, quantisation: "Q4_K_M", size_gb: 9.3, licence: "Apache-2.0", verdict: "cpu", quality: 9 },
  { id: "llama31-8b", name: "llama3.1:8b-instruct-q4_K_M", display: "Llama 3.1 8B", family: "Llama", vendor: "Meta", parameters_b: 8, quantisation: "Q4_K_M", size_gb: 4.9, licence: "Llama 3.1 Community", verdict: "gpu", quality: 7 },
  { id: "deepseek-r1-8b", name: "deepseek-r1:8b-0528-qwen3-q4_K_M", display: "DeepSeek-R1 8B", family: "DeepSeek", vendor: "DeepSeek", parameters_b: 8.2, quantisation: "Q4_K_M", size_gb: 5.2, licence: "MIT", verdict: "gpu", quality: 7 },
  { id: "mistral-nemo-12b", name: "mistral-nemo:12b-instruct-2407-q4_K_M", display: "Mistral Nemo 12B", family: "Mistral", vendor: "Mistral AI", parameters_b: 12.2, quantisation: "Q4_K_M", size_gb: 7.5, licence: "Apache-2.0", verdict: "wont_fit", quality: 8 },
];

const ACCOUNTS = { admin: { token: "csrf-admin", role: "admin" }, rita: { token: "csrf-rita", role: "reviewer" } } as const;
type User = keyof typeof ACCOUNTS;

interface DownloadJob {
  download_id: string;
  name: string;
  state: "downloading" | "complete" | "cancelled" | "failed";
  phase: string;
  total_bytes: number;
  completed_bytes: number;
  percent: number;
  speed_bps: number;
  eta_s: number | null;
  error: string | null;
}

interface VerificationJob {
  verification_id: string;
  name: string;
  state: "running" | "done";
  result?: unknown;
  readyAt: number;
}

const digestOf = (name: string): string => `sha256:${Buffer.from(name).toString("hex").padEnd(64, "0").slice(0, 64)}`;
const MIME: Record<string, string> = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml", ".json": "application/json" };

export interface FakeServer {
  server: Server;
  reset: (options?: Partial<Options>) => void;
  close: () => Promise<void>;
}

const SERVICES = [
  { connection_id: "model_downloads", label: "Model downloads", hosts: ["registry.ollama.ai"], purpose: "Ollama downloads the open models that you choose.", sends: "Only the name of the model.", needs_key: false, key_url: null },
  { connection_id: "model_search", label: "Model search", hosts: ["ollama.com", "huggingface.co"], purpose: "Looks up models beyond the curated list.", sends: "Only the words you search for.", needs_key: false, key_url: null },
  { connection_id: "anthropic", label: "Claude", hosts: ["api.anthropic.com"], purpose: "Answers with a Claude model from Anthropic.", sends: "Masked evidence and findings of each new investigation.", needs_key: true, key_url: "https://example.org/keys" },
  { connection_id: "openai", label: "OpenAI", hosts: ["api.openai.com"], purpose: "Answers with a GPT or Codex model from OpenAI.", sends: "Masked evidence and findings of each new investigation.", needs_key: true, key_url: "https://example.org/keys" },
  { connection_id: "ollama_cloud", label: "Ollama Cloud", hosts: ["ollama.com"], purpose: "Answers with a large open model that Ollama hosts.", sends: "Masked evidence and findings of each new investigation.", needs_key: true, key_url: "https://example.org/keys" },
];

const AGENTS = [
  { provider: "claude_code", label: "Claude Code", sign_in_command: "claude auth login", install_page: "https://example.org/claude-code", model: { name: "sonnet", display: "Claude Sonnet" } },
  { provider: "codex", label: "Codex", sign_in_command: "codex login", install_page: "https://example.org/codex", model: { name: "default", display: "Codex default" } },
];

const ONLINE_MODELS: Record<string, { name: string; display: string }[]> = {
  anthropic: [
    { name: "claude-opus-5-6", display: "Claude Opus 5.6" },
    { name: "claude-sonnet-5-6", display: "Claude Sonnet 5.6" },
    { name: "claude-haiku-5-5", display: "Claude Haiku 5.5" },
  ],
  openai: [{ name: "gpt-example-codex", display: "gpt-example-codex" }],
  ollama_cloud: [{ name: "gpt-oss:120b", display: "gpt-oss:120b" }],
};

const LIBRARY = [
  { source: "ollama", name: "phi4", title: "phi4", summary: "Phi-4 is an open model from Microsoft.", downloads: 9100000, updated: "2026-09-10", parameters_b: [3.8, 14], abilities: ["tools"], fits: true },
  { source: "ollama", name: "gpt-oss", title: "gpt-oss", summary: "Open models from OpenAI.", downloads: 31000000, updated: "2026-08-20", parameters_b: [20, 120], abilities: ["tools", "thinking"], fits: true },
  { source: "ollama", name: "kimi-k2", title: "kimi-k2", summary: "A very large model.", downloads: 800000, updated: "2026-11-02", parameters_b: [1000], abilities: [], fits: false },
  { source: "huggingface", repo: "bartowski/Phi-4-mini-GGUF", title: "bartowski/Phi-4-mini-GGUF", downloads: 52000, likes: 140, updated: "2026-07-01", parameters_b: [3.8], abilities: [], fits: true },
].map((item) => ({ ...item, verified: false }));

export function startFakeServer(port: number, distDir: string): Promise<FakeServer> {
  let options: Options;
  let decided: Record<string, unknown> | null = null;
  let writes = 0;
  let setup: { step: number; model_name: string | null; completed: boolean; rules_only?: boolean };
  let loaded = new Set<string>();
  let installed: Map<string, string>;
  let active: { name: string; digest: string; tokens_per_second: number; verified_at: string; provider?: string } | null;
  let downloads: DownloadJob[];
  let verifications: Map<string, VerificationJob>;
  let verified: Set<string>;
  let reviewers: string[];
  let connections: Map<string, { allowed: boolean; key: string | null }>;
  let changes: { connection_id: string; label: string; action: string; actor: string; at: string }[];
  let timer: NodeJS.Timeout | undefined;
  let failures = 0;
  let expired = false;
  let passwords: Record<string, string>;
  let agentsAllowed: Set<string>;
  let servers: { address: string; key: string }[];
  let domains: { domain: string; note: string; added_by: string | null; added_at: string | null; fixed: boolean }[];
  let channels: Record<string, unknown>[];
  let tokens: Record<string, unknown>[];
  let questions: Record<string, unknown>[];

  const reset = (next: Partial<Options> = {}) => {
    options = { inbox: false, locked: false, takenByOther: false, modelled: false, offline: false, failVerification: false, failDownload: false, sso: undefined, ssoRefused: undefined, noGpu: false, smallDisk: false, hardwareDelayMs: 0, demoHint: false, defaultAdmin: false, noEngine: false, stoppedEngine: false, noAgents: false, lateRequests: 0, connected: [], online: null, setupToken: null, installed: [], verified: [], completed: false, active: null, ...next };
    setup = { step: 1, model_name: null, completed: options.completed };
    decided = null;
    writes = 0;
    installed = new Map(options.installed.map((name) => [name, digestOf(name)]));
    loaded = new Set(options.active ? [options.active] : []);
    active = options.active
      ? { name: options.active, digest: digestOf(options.active), tokens_per_second: 41.7, verified_at: "2026-12-01T10:00:00Z" }
      : null;
    if (options.online) active = { name: options.online.name, digest: `online:${options.online.provider}`, tokens_per_second: 96.2, verified_at: "2026-12-01T10:00:00Z", provider: options.online.provider };
    connections = new Map(SERVICES.map((s) => [s.connection_id, { allowed: !s.needs_key || options.connected.includes(s.connection_id), key: options.connected.includes(s.connection_id) ? "4f2a" : null }]));
    changes = [];
    downloads = [];
    verifications = new Map();
    verified = new Set([...options.verified, ...(options.active ? [options.active] : [])]);
    reviewers = [];
    failures = 0;
    expired = false;
    agentsAllowed = new Set();
    servers = [];
    domains = [{ domain: "models.corp.example", note: "Set in the configuration", added_by: null, added_at: null, fixed: true }];
    channels = [];
    tokens = [];
    questions = [];
    passwords = { admin: "admin-pass", rita: "rita-pass" };
    if (timer) clearInterval(timer);
    timer = setInterval(tick, 200);
  };

  const tick = () => {
    for (const job of downloads) {
      if (job.state !== "downloading") continue;
      if (options.failDownload && downloads.indexOf(job) === 0 && job.percent >= 30) {
        job.state = "failed";
        job.error = "The connection to the model library was lost at 30%.";
        continue;
      }
      job.completed_bytes = Math.min(job.total_bytes, job.completed_bytes + job.total_bytes * 0.1);
      job.percent = Math.round((job.completed_bytes / job.total_bytes) * 1000) / 10;
      job.speed_bps = 42_000_000;
      job.eta_s = Math.round((job.total_bytes - job.completed_bytes) / job.speed_bps);
      if (job.completed_bytes >= job.total_bytes) {
        job.state = "complete";
        job.eta_s = null;
        installed.set(job.name, digestOf(job.name));
      }
    }
  };

  const json = (response: ServerResponse, status: number, body: unknown) => {
    response.writeHead(status, { "content-type": "application/json" });
    response.end(JSON.stringify(body));
  };

  const body = async (request: IncomingMessage): Promise<Record<string, unknown>> => {
    const chunks: Buffer[] = [];
    for await (const chunk of request) chunks.push(chunk as Buffer);
    const text = Buffer.concat(chunks).toString();
    return text ? (JSON.parse(text) as Record<string, unknown>) : {};
  };

  const userOf = (request: IncomingMessage): User | null => {
    const match = /sid=(admin|rita)/.exec(request.headers.cookie ?? "");
    return match ? (match[1] as User) : null;
  };

  const verdictOf = (entry: Entry): Entry["verdict"] => (options.noGpu && entry.verdict === "gpu" ? "cpu" : entry.verdict);
  const diskFree = () => (options.smallDisk ? 3 : 412);
  const catalogueJson = () => ({
    models: CATALOGUE.map((entry) => ({
      id: entry.id,
      name: entry.name,
      display: entry.display,
      family: entry.family,
      vendor: entry.vendor,
      parameters_b: entry.parameters_b,
      quantisation: entry.quantisation,
      size_gb: entry.size_gb,
      context_length: 40960,
      licence: entry.licence,
      licence_url: "https://example.org/licence",
      quality: entry.quality,
      structured_output: entry.family === "DeepSeek" ? "partial" : "supported",
      reasoning: entry.family === "DeepSeek",
      eval_suitable: entry.family !== "DeepSeek",
      notes: "",
      fit: {
        verdict: verdictOf(entry),
        estimate_gb: entry.verdict === "wont_fit" ? 24.5 : Math.round(entry.size_gb * 1.2 * 10) / 10,
        explanation:
          verdictOf(entry) === "gpu"
            ? `Needs about ${(entry.size_gb * 1.2).toFixed(1)} GB; your GPU has 11.2 GB free.`
            : verdictOf(entry) === "cpu"
              ? `Needs about ${(entry.size_gb * 1.2).toFixed(1)} GB; it is more than the GPU has free, so it will use RAM.`
              : `Needs about ${(entry.size_gb * 1.2).toFixed(1)} GB, more than this machine has free.`,
        disk_ok: entry.size_gb * 1.05 <= diskFree(),
        disk_needed_gb: entry.size_gb * 1.05,
      },
      installed: installed.has(entry.name),
      active: active?.name === entry.name,
    })),
    recommendations: options.smallDisk
      ? { best: "qwen3-4b", faster: null, higher_quality: null }
      : options.noGpu
        ? { best: "qwen3-4b", faster: null, higher_quality: "qwen3-8b" }
        : { best: "qwen3-8b", faster: "qwen3-4b", higher_quality: "qwen3-14b" },
  });

  const installedJson = () =>
    [...installed.entries()].map(([name, digest]) => {
      const entry = CATALOGUE.find((item) => item.name === name);
      return {
        name,
        digest,
        size_bytes: Math.round((entry?.size_gb ?? 3) * 1e9),
        modified_at: "2026-12-01T10:00:00Z",
        family: entry?.family ?? null,
        display: entry?.display ?? name,
        licence: entry?.licence ?? null,
        licence_url: entry ? "https://example.org/licence" : null,
        parameter_size: entry ? `${entry.parameters_b}B` : null,
        quantisation: entry?.quantisation ?? null,
        catalogued: Boolean(entry),
        verification: verified.has(name)
          ? { verification_id: "v1", passed: true, tokens_per_second: 41.7, verified_at: "2026-12-01T10:00:00Z" }
          : null,
        active: active?.name === name,
        loaded: loaded.has(name) ? { size_bytes: 5900000000, gpu_share: 1 } : null,
      };
    });

  const activeJson = () => ({
    active: active && { profile_id: "mp_1", provider: "ollama", ...active, ...(active.provider ? { ollama_version: null, family: null, licence: null } : { ollama_version: "0.9.6", family: "Qwen", licence: "Apache-2.0" }) },
    locked: options.locked,
    rules_only: !active && Boolean(setup.rules_only),
  });

  const engineRuns = () => !options.noEngine && !options.stoppedEngine;
  const connectionsJson = () => ({
    connections: SERVICES.map((s) => ({ ...s, allowed: connections.get(s.connection_id)!.allowed, key_hint: connections.get(s.connection_id)!.key, blocked: options.offline ? "This system is in offline mode, so every outside connection is off." : null, updated_by: null, updated_at: null })),
    events: changes,
  });

  const hardware = () => ({
    cpu_model: "AMD Ryzen 7 7700X",
    cpu_cores: 16,
    architecture: "x86_64",
    ram_total_gb: 32,
    ram_free_gb: 21.4,
    disk_path: "/",
    disk_total_gb: 930,
    disk_free_gb: diskFree(),
    gpu_status: options.noGpu ? "none" : "nvidia",
    gpu_note: options.noGpu ? "No supported graphics card was found." : "",
    gpus: options.noGpu ? [] : [{ name: "NVIDIA GeForce RTX 4070", vram_total_mb: 12288, vram_free_mb: 11468 }],
    verdict: options.noGpu
      ? { tier: "small", text: "Your PC can run small models on its processor." }
      : { tier: "mid-size", text: "Your PC can run mid-size models on its GPU." },
  });

  const api = async (request: IncomingMessage, response: ServerResponse, path: string): Promise<void> => {
    const method = request.method ?? "GET";
    const url = new URL(request.url ?? "/", "http://fake");
    const user = userOf(request);
    if (path === "/setup/status") {
      return json(response, 200, { eval_locked: options.locked, offline: options.offline, needs_setup: !options.locked && !setup.completed, needs_account: options.setupToken !== null });
    }
    const sessionOf = (name: User) => {
      const flagged = name === "admin" && options.defaultAdmin;
      return { username: name, role: ACCOUNTS[name].role, csrf_token: ACCOUNTS[name].token, default_password: flagged, default_accounts: flagged ? ["admin"] : [], idle_minutes: 30, federated: Boolean(options.sso) };
    };
    if (path === "/auth/login" && method === "GET") {
      return json(response, 200, { mode: options.sso ?? "local", sso_label: options.sso ? "Example SSO" : null, demo_hint: options.demoHint ? "Demo reviewer: rita / rita-pass" : null });
    }
    if (path === "/auth/sso/start") {
      const refused = options.ssoRefused;
      expired = false;
      response.writeHead(303, { location: refused ? `/#/sign-in/${refused}` : "/", ...(refused ? {} : { "set-cookie": "sid=rita; Path=/; HttpOnly" }) });
      response.end();
      return;
    }
    if (path === "/auth/login" && method === "POST") {
      if (failures >= 3) return json(response, 429, { detail: "too many failed sign-in attempts; try again later" });
      const credentials = await body(request);
      const name = (["admin", "rita"] as const).find((candidate) => credentials["username"] === candidate && credentials["password"] === passwords[candidate]) ?? null;
      if (!name) {
        failures += 1;
        return json(response, 401, { detail: "invalid credentials" });
      }
      failures = 0;
      expired = false;
      response.setHeader("set-cookie", `sid=${name}; Path=/; HttpOnly`);
      return json(response, 200, sessionOf(name));
    }
    if (path === "/setup/account" && method === "POST") {
      const first = await body(request);
      if (!options.setupToken || first["token"] !== options.setupToken) return json(response, 404, { detail: "this address cannot create the first account" });
      passwords.admin = String(first["password"]);
      options.setupToken = null;
      expired = false;
      response.setHeader("set-cookie", "sid=admin; Path=/; HttpOnly");
      return json(response, 201, sessionOf("admin"));
    }
    if (!user || expired) return json(response, 401, { detail: "session expired" });
    if (path === "/auth/me") return json(response, 200, sessionOf(user));
    if (path === "/auth/password" && method === "POST") {
      const next = await body(request);
      if (next["current_password"] !== passwords[user]) return json(response, 403, { detail: "the current password is wrong" });
      passwords[user] = String(next["new_password"]);
      if (user === "admin") options.defaultAdmin = false;
      return json(response, 200, sessionOf(user));
    }
    if (path === "/auth/logout") {
      response.setHeader("set-cookie", "sid=; Path=/; Max-Age=0");
      return json(response, 200, { status: "logged_out" });
    }
    if (path === "/models/active" && method === "GET") return json(response, 200, activeJson());
    if (path === "/incidents/page") {
      const items = options.inbox ? [{
        incident_id: url.searchParams.has("cursor") ? "INC-older" : "INC-newer",
        environment: "production",
        status: "awaiting_review",
        asset: url.searchParams.has("cursor") ? "Older critical incident" : "Recent incident",
        severity: url.searchParams.has("cursor") ? "S1" : "S2",
        signal_count: 1,
        first_observed: null,
        deadline: null,
        stage: null,
        review_status: "pending",
        current_revision: 1,
      }] : [];
      return json(response, 200, {
        items,
        next_cursor: options.inbox && !url.searchParams.has("cursor") ? "later" : null,
        all_count: options.inbox ? 2 : 0,
        pending_count: options.inbox ? 2 : 0,
        active_count: 0,
      });
    }
    if (path === "/incidents") return json(response, 200, []);
    if (path === "/bundles") return json(response, 200, BUNDLES);
    if (path === "/bundles/golden/runs") return json(response, 202, { incident_id: "INC-1" });
    if (path === "/incidents/INC-1") {
      return json(response, 200, { incident_id: "INC-1", environment: "demo", status: "investigating", asset: null, severity: null, signal_count: 0, first_observed: null, deadline: null, stage: null, review_status: "none", current_revision: null, latest_event_seq: 0, active_run_id: "run-1", revisions: [] });
    }
    if (path === "/incidents/" + GOLDEN.identity.incident_id) {
      return json(response, 200, { incident_id: GOLDEN.identity.incident_id, environment: "production", status: decided ? "reviewed" : "awaiting_review", asset: "zephyr-sales-dashboard", severity: "S2", signal_count: 2, first_observed: null, deadline: null, stage: null, review_status: "awaiting_review", current_revision: 1, latest_event_seq: 0, active_run_id: null, revisions: [1] });
    }
    if (path === `/incidents/${GOLDEN.identity.incident_id}/packages/1`) {
      return json(response, 200, { ...(options.modelled ? modelledPackage() : GOLDEN), review: { ...GOLDEN.review, ...decided } });
    }
    if (path === `/incidents/${GOLDEN.identity.incident_id}/packages/1/review` && method === "POST") {
      const sent = await body(request);
      const [state, outcome] = OUTCOMES[String(sent["decision"])] ?? ["", ""];
      writes += 1;
      if (request.headers["x-csrf-token"] !== ACCOUNTS[user].token) return json(response, 403, { detail: "csrf token missing or wrong" });
      if (options.takenByOther || decided || sent["fingerprint"] !== GOLDEN.fingerprint || !state) {
        decided ??= { decision_state: "rejected", outcome: "Recommendation rejected", reviewer_reference: "sam", decided_at: "2026-12-14T09:50:00Z", reason: "decided first" };
        return json(response, 409, { detail: "stale" });
      }
      decided = {
        decision_state: state,
        outcome,
        resolution: state === "approved" ? "Approval records a decision. It does not confirm that the incident is resolved." : null,
        reviewer_reference: user,
        decided_at: "2026-12-14T09:50:00Z",
        reason: sent["reason"] ?? null,
        question: sent["question"] ?? null,
      };
      return json(response, 200, { decision: sent["decision"], outcome, replayed: false });
    }
    if (path === `/incidents/${GOLDEN.identity.incident_id}/questions`) {
      if (method === "POST") {
        const asked = String((await body(request))["question"]);
        questions.push({
          question_id: `q${questions.length + 1}`,
          revision: 1,
          question: asked,
          answer: { source: "model", sentences: [{ text: "The code was changed 20 minutes before the failure.", cites: ["E20"] }], missing: null, note: null, records: [] },
        });
        return json(response, 200, questions.at(-1));
      }
      return json(response, 200, questions);
    }
    if (path === "/tokens" && method === "GET") return json(response, 200, { tokens });
    if (path === "/tokens" && method === "POST") {
      const next = await body(request);
      tokens.push({ token_id: `t${tokens.length + 1}`, label: next["label"], created_at: "2026-12-14T09:30:00Z", expires_at: "2027-03-14T09:30:00Z", last_seen_at: null });
      return json(response, 200, { token: "trc_example", tokens });
    }
    if (path.startsWith("/tokens/") && method === "DELETE") {
      tokens = tokens.filter((t) => t["token_id"] !== path.split("/")[2]);
      return json(response, 200, { tokens });
    }
    if (path === "/projects") {
      return json(response, 200, [{ project: "parcel-hub", monitored: true, checked_at: "2026-12-14T09:30:00Z", note: "2 abnormal signals" }]);
    }
    if (path === "/reports" && method === "POST") {
      const report = await body(request);
      return report["project"] === "parcel-hub" && String(report["text"]).length >= 8
        ? json(response, 202, { incident_id: "INC-1" })
        : json(response, 422, { detail: "unusable report" });
    }
    if (path.endsWith("/trial") && method === "POST") {
      if (request.headers["x-csrf-token"] !== ACCOUNTS[user].token) return json(response, 403, { detail: "csrf token missing or wrong" });
      const draft = await body(request);
      const good = String(draft["text"]).includes("src.net_amount_minor as net_cents");
      return json(response, 200, {
        status: good ? "confirmed" : "fails",
        summary: good ? "Your draft runs and returns what the query returned before the failure." : "Your draft does not run on made-up rows.",
        reproduced: true,
        recorded_error: null,
        steps: [{ step: "changed", title: "With your draft", ran: good, outcome: good ? "runs and returns 4 rows, the same as before" : "fails on invalid SQL", columns: ["order_id"], rows: good ? 4 : null }],
        assumptions: ["The rows are made up."],
        evidence_ids: [draft["evidence_id"]],
        engine: "DuckDB",
      });
    }
    if (/^\/runs\/[^/]+\/events$/.test(path)) return json(response, 200, Number(url.searchParams.get("after_seq")) ? [] : STEPS);
    if (path.startsWith("/runs/")) return json(response, 200, []);
    if (ACCOUNTS[user].role !== "admin") return json(response, 403, { detail: "administrator role required" });
    if (method !== "GET") {
      if (request.headers["x-csrf-token"] !== ACCOUNTS[user].token) return json(response, 403, { detail: "csrf token missing or wrong" });
      if (options.locked) return json(response, 423, { detail: "locked for evaluation" });
    }
    if (path === "/setup/state" && method === "GET") return json(response, 200, setup);
    if (path === "/setup/state" && method === "PUT") {
      const next = await body(request);
      setup = { ...setup, step: Number(next["step"]), model_name: (next["model_name"] as string | null) ?? null };
      return json(response, 200, setup);
    }
    if (path === "/setup/reviewer") {
      const next = await body(request);
      const username = String(next["username"]);
      if (reviewers.includes(username)) return json(response, 409, { detail: "that username is taken" });
      reviewers.push(username);
      return json(response, 201, { username, role: "reviewer" });
    }
    if (path === "/setup/complete") {
      const rulesOnly = Boolean((await body(request))["rules_only"]);
      if (!active && !rulesOnly) return json(response, 409, { detail: "choose and verify a model first" });
      setup = { ...setup, completed: true, rules_only: rulesOnly };
      return json(response, 200, setup);
    }
    if (path.startsWith("/models/") && options.lateRequests > 0) {
      options.lateRequests -= 1;
      return json(response, 502, { detail: "The model service is not reachable." });
    }
    if (path === "/models/status") return json(response, 200, { locked: options.locked, offline: options.offline, ollama_reachable: engineRuns(), ollama_version: engineRuns() ? "0.9.6" : null, ollama_state: engineRuns() ? "running" : options.noEngine ? "missing" : "stopped", can_start_ollama: options.stoppedEngine, install_page: "https://example.org/ollama", online_available: true });
    if (path === "/models/ollama/start") {
      options.stoppedEngine = false;
      return json(response, 200, { ollama_state: "running" });
    }
    if (path === "/models/agents") {
      const agents = AGENTS.map(({ model, ...agent }) => {
        const installedHere = agent.provider === "claude_code" && !options.noAgents;
        const usable = installedHere && agentsAllowed.has(agent.provider);
        return { ...agent, installed: installedHere, signed_in: installedHere, version: installedHere ? "2.1.0" : null, allowed: usable, models: usable ? [{ ...model, provider: agent.provider, active: active?.name === model.name, verification: null }] : [] };
      });
      return json(response, 200, { agents });
    }
    const serverJson = () => ({
      custom: true,
      servers: servers.map((s, n) => ({ server_id: `srv_${n + 1}`, address: s.address, label: "", configured: false, key_hint: null, outside: null, kind: "llamacpp", version: "b7000", state: "running", problem: null, models: [{ name: "qwen3-30b", display: "qwen3-30b", provider: `srv_${n + 1}`, active: active?.name === "qwen3-30b", verification: null }] })),
    });
    if (path === "/models/servers" && method === "GET") return json(response, 200, serverJson());
    if (path === "/models/servers" && method === "POST") {
      const next = await body(request);
      const host = new URL(String(next["address"])).hostname;
      if (host.endsWith(".example") && !domains.some((d) => d.domain === host)) return json(response, 409, { detail: `${host} is not an allowed domain. Add it in Settings under Network access.` });
      servers.push({ address: String(next["address"]), key: "" });
      return json(response, 200, serverJson());
    }
    const networkJson = () => ({ domains, editable: true, offline: options.offline });
    if (path === "/models/network" && method === "GET") return json(response, 200, networkJson());
    if (path === "/models/network" && method === "POST") {
      const next = await body(request);
      const domain = String(next["domain"]).toLowerCase();
      if (!domain.includes(".")) return json(response, 422, { detail: "Write a domain such as models.example.com." });
      domains.push({ domain, note: String(next["note"] ?? ""), added_by: "admin", added_at: "2026-12-14T09:30:00Z", fixed: false });
      return json(response, 200, { added: domain, ...networkJson() });
    }
    if (path === "/models/network" && method === "DELETE") {
      domains = domains.filter((d) => d.domain !== url.searchParams.get("domain"));
      return json(response, 200, networkJson());
    }
    if (path === "/models/notifications" && method === "GET") return json(response, 200, { channels });
    if (path === "/models/notifications" && method === "POST") {
      const next = await body(request);
      channels.push({ channel_id: `ntf_${channels.length + 1}`, kind: next["kind"], label: next["label"] || "Webhook", host: "tickets.example.com", project_scope: null, when_to_send: next["when"], with_detail: next["detail"], signed: true, last: null });
      return json(response, 200, { channel_id: "ntf_1", signing_secret: "an-example-secret", channels });
    }
    if (/^\/models\/notifications\/\w+\/test$/.test(path)) {
      channels[0]!["last"] = { status: "sent", problem: null, at: "2026-12-14T09:31:00Z" };
      return json(response, 200, { channels });
    }
    if (path.startsWith("/models/notifications/") && method === "DELETE") {
      channels = [];
      return json(response, 200, { channels });
    }
    if (path === "/models/connections") return json(response, 200, connectionsJson());
    const connection = /^\/models\/connections\/([a-z_]+)(\/key)?$/.exec(path);
    if (connection) {
      if (AGENTS.some((a) => a.provider === connection[1])) {
        if (Boolean((await body(request))["allowed"])) agentsAllowed.add(connection[1]!);
        else agentsAllowed.delete(connection[1]!);
        return json(response, 200, connectionsJson());
      }
      const held = connections.get(connection[1] ?? "");
      if (!held) return json(response, 404, { detail: "unknown connection" });
      const next = method === "PUT" ? await body(request) : {};
      if (!connection[2]) held.allowed = Boolean(next["allowed"]);
      else if (method === "DELETE") held.key = null;
      else if (String(next["key"]).length < 20) return json(response, 422, { detail: "that does not look like a complete key" });
      else held.key = String(next["key"]).slice(-4);
      const action = connection[2] ? (method === "DELETE" ? "key removed" : "key saved") : held.allowed ? "allowed" : "stopped";
      changes.unshift({ connection_id: connection[1]!, label: SERVICES.find((s) => s.connection_id === connection[1])!.label, action, actor: "admin", at: new Date().toISOString() });
      return json(response, 200, connectionsJson());
    }
    const online = /^\/models\/online\/([a-z_]+)\/models$/.exec(path);
    if (online) {
      const held = connections.get(online[1] ?? "");
      if (!held?.allowed || !held.key) return json(response, 409, { detail: "This connection is not allowed." });
      return json(response, 200, {
        models: (ONLINE_MODELS[online[1] ?? ""] ?? []).map((m) => ({ ...m, provider: online[1], active: active?.name === m.name, verification: verified.has(m.name) ? { verification_id: "v2", passed: true, tokens_per_second: 96.2, verified_at: "2026-12-01T10:00:00Z" } : null })),
      });
    }
    if (path === "/models/hardware") {
      if (options.hardwareDelayMs) await new Promise((done) => setTimeout(done, options.hardwareDelayMs));
      return json(response, 200, hardware());
    }
    if (path === "/models/catalogue") return json(response, 200, catalogueJson());
    if (path === "/models/installed" && method === "GET" && !engineRuns()) return json(response, 502, { detail: "Ollama is not running." });
    if (path === "/models/installed" && method === "GET") return json(response, 200, installedJson());
    if (path === "/models/installed/eject") {
      const name = String((await body(request))["name"]);
      loaded.delete(name);
      return json(response, 200, { ejected: name, freed: true });
    }
    if (path === "/models/installed" && method === "DELETE") {
      const name = url.searchParams.get("name") ?? "";
      if (active?.name === name) return json(response, 409, { detail: "the active model cannot be deleted" });
      installed.delete(name);
      return json(response, 200, { deleted: name });
    }
    if (path === "/models/downloads" && method === "GET") return json(response, 200, downloads);
    if (path === "/models/downloads" && method === "POST") {
      if (options.offline) return json(response, 409, { detail: "downloads are disabled because the system is offline" });
      const next = await body(request);
      const name = String(next["name"]);
      const entry = CATALOGUE.find((item) => item.name === name);
      const total = Math.round((entry?.size_gb ?? 3) * 1e9);
      const job: DownloadJob = { download_id: `dl${String(downloads.length + 1).padStart(10, "0")}ab`, name, state: "downloading", phase: "Downloading", total_bytes: total, completed_bytes: 0, percent: 0, speed_bps: 0, eta_s: null, error: null };
      downloads.push(job);
      return json(response, 200, job);
    }
    const cancel = /^\/models\/downloads\/([a-z0-9]+)\/cancel$/.exec(path);
    if (cancel) {
      const job = downloads.find((item) => item.download_id === cancel[1]);
      if (!job) return json(response, 404, { detail: "unknown download" });
      job.state = "cancelled";
      return json(response, 200, job);
    }
    const events = /^\/models\/downloads\/([a-z0-9]+)\/events$/.exec(path);
    if (events) {
      const job = downloads.find((item) => item.download_id === events[1]);
      if (!job) return json(response, 404, { detail: "unknown download" });
      response.writeHead(200, { "content-type": "text/event-stream", "cache-control": "no-store" });
      const send = () => {
        response.write(`data: ${JSON.stringify(job)}\n\n`);
        if (job.state !== "downloading") {
          clearInterval(pump);
          response.end();
        }
      };
      const pump = setInterval(send, 250);
      request.on("close", () => clearInterval(pump));
      send();
      return;
    }
    if (path === "/models/verifications" && method === "POST") {
      const next = await body(request);
      const name = String(next["name"]);
      const job: VerificationJob = { verification_id: `ver${verifications.size + 1}`, name, state: "running", readyAt: Date.now() + 1200 };
      verifications.set(job.verification_id, job);
      return json(response, 200, { verification_id: job.verification_id, name, state: "running" });
    }
    const check = /^\/models\/verifications\/([a-z0-9]+)$/.exec(path);
    if (check) {
      const job = verifications.get(check[1] ?? "");
      if (!job) return json(response, 404, { detail: "unknown verification" });
      if (Date.now() < job.readyAt) return json(response, 200, { verification_id: job.verification_id, name: job.name, state: "running" });
      const passed = !options.failVerification;
      if (passed) verified.add(job.name);
      const checks = passed
        ? [
            { check_id: "responds", label: "Responds to a prompt", passed: true, detail: "It answered." },
            { check_id: "structured", label: "Returns valid structured output", passed: true, detail: "The answer matched Tracer's schema." },
            { check_id: "digest", label: "Exact version is recorded", passed: true, detail: `Digest ${digestOf(job.name).slice(0, 19)}.` },
          ]
        : [
            { check_id: "responds", label: "Responds to a prompt", passed: true, detail: "It answered." },
            { check_id: "structured", label: "Returns valid structured output", passed: false, detail: "The answer did not match the schema: 3 problem(s)." },
          ];
      return json(response, 200, { verification_id: job.verification_id, name: job.name, state: "done", result: { name: job.name, digest: digestOf(job.name), ollama_version: "0.9.6", passed, tokens_per_second: passed ? 41.7 : null, checks } });
    }
    if (path === "/models/active" && method === "POST") {
      const next = await body(request);
      const name = String(next["name"]);
      const provider = next["provider"] ? String(next["provider"]) : undefined;
      if (!provider && !installed.has(name)) return json(response, 404, { detail: "the model is not installed" });
      if (!verified.has(name)) return json(response, 409, { detail: "the model must pass verification before it can be activated" });
      active = { name, digest: provider ? `online:${provider}` : digestOf(name), tokens_per_second: 41.7, verified_at: new Date().toISOString(), ...(provider ? { provider } : {}) };
      return json(response, 200, { active: activeJson().active });
    }
    if (path === "/models/browse") {
      if (options.offline) return json(response, 409, { detail: "browsing is disabled because the system is offline" });
      const words = (url.searchParams.get("q") ?? "").toLowerCase();
      const source = url.searchParams.get("source");
      return json(response, 200, { items: LIBRARY.filter((item) => item.source === source && item.title.toLowerCase().includes(words)), verified: false });
    }
    if (path === "/models/browse/variants") {
      const ref = url.searchParams.get("ref") ?? "";
      const fit = (verdict: string, size: number) => ({ verdict, estimate_gb: size + 1, explanation: "", disk_ok: true, disk_needed_gb: size });
      const version = (tag: string, size: number, verdict: string) => ({ source: url.searchParams.get("source"), title: ref, name: `${ref}:${tag}`, tag, size_gb: size, verified: false, fit: fit(verdict, size) });
      return json(response, 200, { items: [version("3.8b", 2.5, "gpu"), version("14b", 9.1, "gpu"), version("14b-fp16", 29, "wont_fit")] });
    }
    return json(response, 404, { detail: "unknown route" });
  };

  const serve = async (request: IncomingMessage, response: ServerResponse): Promise<void> => {
    const url = new URL(request.url ?? "/", "http://fake");
    if (url.pathname === "/__reset" && request.method === "POST") {
      reset((await body(request)) as Partial<Options>);
      return json(response, 200, { ok: true });
    }
    if (url.pathname === "/__expire" && request.method === "POST") {
      expired = true;
      return json(response, 200, { ok: true });
    }
    if (url.pathname === "/__state") return json(response, 200, { installed: [...installed.keys()], active: active?.name ?? null, setup, reviewers, writes, decided });
    if (url.pathname.startsWith("/api/v1/")) return api(request, response, url.pathname.slice("/api/v1".length));
    const file = normalize(join(distDir, url.pathname === "/" ? "index.html" : url.pathname));
    if (!file.startsWith(distDir)) return json(response, 403, { detail: "forbidden" });
    try {
      const content = await readFile(file);
      response.writeHead(200, { "content-type": MIME[extname(file)] ?? "application/octet-stream" });
      response.end(content);
    } catch {
      response.writeHead(200, { "content-type": "text/html" });
      response.end(await readFile(join(distDir, "index.html")));
    }
  };

  reset();
  const server = createServer((request, response) => {
    serve(request, response).catch(() => {
      if (!response.headersSent) json(response, 500, { detail: "fake server error" });
    });
  });
  return new Promise((resolve) => {
    server.listen(port, "127.0.0.1", () =>
      resolve({
        server,
        reset,
        close: () =>
          new Promise<void>((done) => {
            if (timer) clearInterval(timer);
            server.closeAllConnections();
            server.close(() => done());
          }),
      }),
    );
  });
}
