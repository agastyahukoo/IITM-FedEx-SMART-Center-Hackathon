import { ApiError, call } from "../api";
import type {
  ActiveProfile,
  ActiveState,
  BrowseItem,
  Catalogue,
  Download,
  Hardware,
  InstalledModel,
  ServiceStatus,
  SetupState,
  SetupStatus,
  VerificationJob,
} from "./types";

const post = (body?: unknown): RequestInit => ({
  method: "POST",
  body: body === undefined ? undefined : JSON.stringify(body),
});

export const modelsApi = {
  setupStatus: () => call<SetupStatus>("/setup/status"),
  setupState: () => call<SetupState>("/setup/state"),
  saveSetupState: (step: number, modelName: string | null) =>
    call<SetupState>("/setup/state", { method: "PUT", body: JSON.stringify({ step, model_name: modelName }) }),
  createReviewer: (username: string, password: string) =>
    call<{ username: string }>("/setup/reviewer", post({ username, password })),
  completeSetup: () => call<SetupState>("/setup/complete", post()),
  active: () => call<ActiveState>("/models/active"),
  status: () => call<ServiceStatus>("/models/status"),
  hardware: () => call<Hardware>("/models/hardware"),
  catalogue: () => call<Catalogue>("/models/catalogue"),
  installed: () => call<InstalledModel[]>("/models/installed"),
  downloads: () => call<Download[]>("/models/downloads"),
  startDownload: (name: string) => call<Download>("/models/downloads", post({ name })),
  cancelDownload: (id: string) => call<Download>(`/models/downloads/${id}/cancel`, post()),
  startVerification: (name: string) => call<VerificationJob>("/models/verifications", post({ name })),
  verification: (id: string) => call<VerificationJob>(`/models/verifications/${id}`),
  activate: (name: string) => call<{ active: ActiveProfile }>("/models/active", post({ name })),
  remove: (name: string) =>
    call<{ deleted: string }>(`/models/installed?name=${encodeURIComponent(name)}`, { method: "DELETE" }),
  browse: (source: string, query: string) =>
    call<{ items: BrowseItem[] }>(`/models/browse?source=${source}&q=${encodeURIComponent(query)}`),
  variants: (source: string, ref: string) =>
    call<{ items: BrowseItem[] }>(`/models/browse/variants?source=${source}&ref=${encodeURIComponent(ref)}`),
  runSample: () => call<{ incident_id: string }>("/bundles/golden/runs", post()),
};

export function problemText(error: unknown, fallback = "Something went wrong. Please try again."): string {
  if (error instanceof ApiError) {
    const body = error.body as { detail?: unknown } | null;
    if (body && typeof body.detail === "string") return body.detail;
    if (error.status === 423) return "Models are locked for evaluation.";
    if (error.status === 403) return "Only an administrator can do that.";
  }
  return fallback;
}

export function isLocked(error: unknown): boolean {
  return error instanceof ApiError && error.status === 423;
}
