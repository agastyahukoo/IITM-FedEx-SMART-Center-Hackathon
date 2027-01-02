import { ApiError, call } from "../api";
import type {
  Agent,
  ActiveProfile,
  ActiveState,
  BrowseItem,
  BrowseSort,
  Channel,
  Catalogue,
  Connections,
  Download,
  Hardware,
  InstalledModel,
  ModelServers,
  Network,
  NewChannel,
  OnlineModel,
  ServiceStatus,
  SetupState,
  SetupStatus,
  VerificationJob,
} from "./types";

const post = (body?: unknown): RequestInit => ({
  method: "POST",
  body: body === undefined ? undefined : JSON.stringify(body),
});

const CHANGED = "tracer-model-changed";

export function onModelChange(heard: () => void): () => void {
  window.addEventListener(CHANGED, heard);
  return () => window.removeEventListener(CHANGED, heard);
}

export const modelsApi = {
  setupStatus: () => call<SetupStatus>("/setup/status"),
  setupState: () => call<SetupState>("/setup/state"),
  saveSetupState: (step: number, modelName: string | null) =>
    call<SetupState>("/setup/state", { method: "PUT", body: JSON.stringify({ step, model_name: modelName }) }),
  createReviewer: (username: string, password: string) =>
    call<{ username: string }>("/setup/reviewer", post({ username, password })),
  completeSetup: (rulesOnly = false) => call<SetupState>("/setup/complete", post({ rules_only: rulesOnly })),
  active: () => call<ActiveState>("/models/active"),
  status: () => call<ServiceStatus>("/models/status"),
  hardware: () => call<Hardware>("/models/hardware"),
  catalogue: () => call<Catalogue>("/models/catalogue"),
  installed: () => call<InstalledModel[]>("/models/installed"),
  downloads: () => call<Download[]>("/models/downloads"),
  startDownload: (name: string) => call<Download>("/models/downloads", post({ name })),
  cancelDownload: (id: string) => call<Download>(`/models/downloads/${id}/cancel`, post()),
  startVerification: (name: string, provider?: string) => call<VerificationJob>("/models/verifications", post({ name, provider })),
  verification: (id: string) => call<VerificationJob>(`/models/verifications/${id}`),
  activate: async (name: string, provider?: string) => {
    const done = await call<{ active: ActiveProfile }>("/models/active", post({ name, provider }));
    window.dispatchEvent(new Event(CHANGED));
    return done;
  },
  startEngine: () => call<{ ollama_state: string }>("/models/ollama/start", post()),
  connections: () => call<Connections>("/models/connections"),
  allow: (id: string, allowed: boolean) => call<Connections>(`/models/connections/${id}`, { method: "PUT", body: JSON.stringify({ allowed }) }),
  saveKey: (id: string, key: string) => call<Connections>(`/models/connections/${id}/key`, { method: "PUT", body: JSON.stringify({ key }) }),
  forgetKey: (id: string) => call<Connections>(`/models/connections/${id}/key`, { method: "DELETE" }),
  online: (id: string) => call<{ models: OnlineModel[] }>(`/models/online/${id}/models`),
  agents: async () => (await call<{ agents: Agent[] }>("/models/agents")).agents,
  servers: () => call<ModelServers>("/models/servers"),
  addServer: (address: string, label: string, key: string) => call<ModelServers>("/models/servers", post({ address, label, key })),
  removeServer: (id: string) => call<ModelServers>(`/models/servers/${id}`, { method: "DELETE" }),
  network: () => call<Network>("/models/network"),
  allowDomain: (domain: string, note: string) => call<Network>("/models/network", post({ domain, note })),
  stopDomain: (domain: string) => call<Network>(`/models/network?domain=${encodeURIComponent(domain)}`, { method: "DELETE" }),
  channels: () => call<{ channels: Channel[] }>("/models/notifications"),
  addChannel: (channel: NewChannel) => call<{ channels: Channel[]; signing_secret?: string | null }>("/models/notifications", post(channel)),
  testChannel: (id: string) => call<{ channels: Channel[] }>(`/models/notifications/${id}/test`, post()),
  removeChannel: (id: string) => call<{ channels: Channel[] }>(`/models/notifications/${id}`, { method: "DELETE" }),
  remove: (name: string) =>
    call<{ deleted: string }>(`/models/installed?name=${encodeURIComponent(name)}`, { method: "DELETE" }),
  eject: async (name: string) => {
    const done = await call<{ freed: boolean }>("/models/installed/eject", post({ name }));
    window.dispatchEvent(new Event(CHANGED));
    return done;
  },
  browse: (source: string, query: string, sort: BrowseSort) =>
    call<{ items: BrowseItem[] }>(`/models/browse?source=${source}&sort=${sort}&q=${encodeURIComponent(query)}`),
  variants: (source: string, ref: string) =>
    call<{ items: BrowseItem[] }>(`/models/browse/variants?source=${source}&ref=${encodeURIComponent(ref)}`),
  runSample: async () => {
    const cases = await call<{ bundle_handle: string; label: string }[]>("/bundles");
    const sample = cases.find((c) => c.label === "golden") ?? cases.find((c) => c.label.includes("agreed")) ?? cases[0];
    return sample ? (await call<{ incident_id: string }>(`/bundles/${encodeURIComponent(sample.bundle_handle)}/runs`, post())).incident_id : null;
  },
};

export function problemText(error: unknown, fallback = "Something went wrong. Please try again."): string {
  if (error instanceof ApiError) {
    const body = error.body as { detail?: unknown } | null;
    if (body && typeof body.detail === "string") return body.detail.charAt(0).toUpperCase() + body.detail.slice(1);
    if (error.status === 423) return "Models are locked for evaluation.";
    if (error.status === 403) return "Only an administrator can do that.";
  }
  return fallback;
}
