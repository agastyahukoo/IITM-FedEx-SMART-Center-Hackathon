import type { Answer, Session } from "../api";
import type { Agent, Catalogue, Connections, Download, OnlineModel, ServiceStatus, VerificationJob } from "../models/types";
import { EXPECTED_CHECKS } from "../models/verifyText";

const DOWNLOAD_MS = 5000;
const TEST_MS = 2600;
const UNKNOWN_SIZE = 4e9;

const EXAMPLES: Record<string, string[]> = {
  claude_code: ["Claude Sonnet", "Claude Opus"],
  anthropic: ["Claude Sonnet", "Claude Opus"],
  codex: ["Codex"],
  openai: ["GPT"],
  ollama_cloud: ["gpt-oss 120B"],
};

const examples = (provider: string): OnlineModel[] => (EXAMPLES[provider] ?? []).map((display) => ({ name: display, display, provider, verification: null, active: false }));

/**
 * Plays the server while the setup is shown again. It answers every request that would change something, so
 * accounts, keys, models and settings stay as they are. Only the sample incident at the end is a real run.
 */
export function play(session: Session, now: () => number = Date.now): Answer {
  const allowed = new Set<string>();
  const keys = new Map<string, string>();
  const sizes = new Map<string, number>();
  const tests = new Map<string, { name: string; began: number }>();
  let job: { name: string; began: number; cancelled: boolean } | null = null;

  const download = (): Download | null => {
    if (!job) return null;
    const part = Math.min((now() - job.began) / DOWNLOAD_MS, 1);
    const total = sizes.get(job.name) ?? UNKNOWN_SIZE;
    return {
      download_id: `demo-${job.began}`,
      name: job.name,
      state: job.cancelled ? "cancelled" : part === 1 ? "complete" : "downloading",
      phase: "Demo download",
      total_bytes: total,
      completed_bytes: total * part,
      percent: part * 100,
      speed_bps: total / (DOWNLOAD_MS / 1000),
      eta_s: ((1 - part) * DOWNLOAD_MS) / 1000,
      error: null,
    };
  };
  const test = (id: string): VerificationJob => {
    const { name, began } = tests.get(id)!;
    if (now() - began < TEST_MS) return { verification_id: id, name, state: "running" };
    const checks = EXPECTED_CHECKS.map((check) => ({ ...check, passed: true, detail: "" }));
    return { verification_id: id, name, state: "done", result: { name, digest: "", ollama_version: null, passed: true, tokens_per_second: null, checks } };
  };
  const connections = (real: Connections): Connections => ({
    ...real,
    connections: real.connections.map((c) => ({ ...c, blocked: null, allowed: allowed.has(c.connection_id), key_hint: keys.get(c.connection_id) ?? null })),
  });

  const read = async (path: string, real: () => Promise<unknown>): Promise<unknown> => {
    if (path === "/setup/state") return { step: 1, model_name: null, completed: false };
    if (path === "/models/installed") return [];
    if (path === "/models/downloads") return [download()].filter(Boolean);
    if (path.startsWith("/models/verifications/")) return test(path.slice("/models/verifications/".length));
    if (path.startsWith("/models/online/")) return { models: examples(path.split("/")[3]!) };
    if (path === "/models/status") return { ...((await real()) as ServiceStatus), ollama_reachable: true, ollama_state: "running", offline: false, locked: false };
    if (path === "/models/connections") return connections((await real()) as Connections);
    if (path === "/models/agents") {
      const { agents } = (await real()) as { agents: Agent[] };
      return { agents: agents.map((a) => ({ ...a, installed: true, signed_in: true, allowed: allowed.has(a.provider), models: examples(a.provider) })) };
    }
    if (path === "/models/catalogue") {
      const found = (await real()) as Catalogue;
      for (const m of found.models) sizes.set(m.name, m.size_gb * 1e9);
      return { ...found, models: found.models.map((m) => ({ ...m, installed: false, active: false })) };
    }
    return real();
  };

  return async (method, path, body, real) => {
    if (method === "GET") return read(path, real);
    if (/^\/bundles\/[^/]+\/runs$/.test(path)) return real();
    const sent = (body ?? {}) as { name?: string; allowed?: boolean; key?: string; step?: number; model_name?: string | null };
    if (path === "/setup/account") return session;
    if (path === "/setup/state") return { step: sent.step, model_name: sent.model_name, completed: false };
    if (path === "/models/downloads") {
      job = { name: sent.name ?? "", began: now(), cancelled: false };
      return download();
    }
    if (path.startsWith("/models/downloads/")) {
      if (job) job.cancelled = true;
      return download();
    }
    if (path === "/models/verifications") {
      const id = `demo-${tests.size + 1}`;
      tests.set(id, { name: sent.name ?? "", began: now() });
      return test(id);
    }
    const [, connection, key] = /^\/models\/connections\/([^/]+)(\/key)?$/.exec(path) ?? [];
    if (connection && key) method === "DELETE" ? keys.delete(connection) : keys.set(connection, (sent.key ?? "").slice(-4));
    else if (connection) sent.allowed ? allowed.add(connection) : allowed.delete(connection);
    return {};
  };
}
