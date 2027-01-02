export type FitVerdict = "gpu" | "cpu" | "wont_fit";

export interface Fit {
  verdict: FitVerdict;
  estimate_gb: number;
  explanation: string;
  disk_ok: boolean;
  disk_needed_gb: number;
}

export interface Gpu {
  name: string;
  vram_total_mb: number;
  vram_free_mb: number;
}

export interface Hardware {
  cpu_model: string;
  cpu_cores: number;
  architecture: string;
  ram_total_gb: number;
  ram_free_gb: number;
  disk_total_gb: number;
  disk_free_gb: number;
  gpu_status: string;
  gpu_note: string;
  gpus: Gpu[];
  verdict: { tier: string; text: string };
}

export interface CatalogModel {
  id: string;
  name: string;
  display: string;
  family: string;
  vendor?: string;
  reasoning?: boolean;
  eval_suitable?: boolean;
  parameters_b: number;
  quantisation: string;
  size_gb: number;
  context_length: number;
  licence: string;
  licence_url: string;
  quality: number;
  structured_output: "supported" | "partial" | "unknown";
  notes: string;
  fit: Fit;
  installed: boolean;
  active: boolean;
}

export interface Catalogue {
  models: CatalogModel[];
  recommendations: { best: string | null; faster: string | null; higher_quality: string | null };
}

export interface VerificationSummary {
  verification_id: string;
  passed: boolean;
  tokens_per_second: number | null;
  verified_at: string | null;
}

export interface InstalledModel {
  name: string;
  digest: string;
  size_bytes: number;
  modified_at: string | null;
  family: string | null;
  display: string;
  licence: string | null;
  licence_url: string | null;
  parameter_size: string | null;
  quantisation: string | null;
  catalogued: boolean;
  verification: VerificationSummary | null;
  active: boolean;
  /** The memory it holds now, or null when it is only on the disk. */
  loaded?: { size_bytes: number; gpu_share: number } | null;
}

export interface ActiveProfile {
  profile_id: string;
  name: string;
  digest: string;
  ollama_version: string | null;
  tokens_per_second: number | null;
  verified_at: string | null;
  family: string | null;
  licence: string | null;
  activated_at?: string | null;
  provider?: string;
}

export interface ActiveState {
  rules_only?: boolean;
  active: ActiveProfile | null;
  locked: boolean;
}

export interface ServiceStatus {
  locked: boolean;
  offline: boolean;
  ollama_reachable: boolean;
  ollama_version: string | null;
  ollama_state?: EngineState;
  can_start_ollama?: boolean;
  install_page?: string | null;
  online_available?: boolean;
  agents_available?: boolean;
  custom_servers?: boolean;
}

export type EngineState = "running" | "starting" | "stopped" | "missing";

export interface Connection {
  connection_id: string;
  label: string;
  hosts: string[];
  purpose: string;
  sends: string;
  needs_key: boolean;
  agent?: boolean;
  key_url: string | null;
  key_hint: string | null;
  allowed: boolean;
  blocked: string | null;
  updated_by: string | null;
  updated_at: string | null;
}

export interface ConnectionEvent {
  connection_id: string;
  label: string;
  action: string;
  actor: string;
  at: string | null;
}

export interface Connections {
  connections: Connection[];
  events: ConnectionEvent[];
}

export interface OnlineModel {
  name: string;
  display: string;
  provider: string;
  verification: VerificationSummary | null;
  active: boolean;
}

export interface Agent {
  provider: string;
  label: string;
  installed: boolean;
  signed_in: boolean;
  version: string | null;
  sign_in_command: string;
  install_page: string;
  allowed: boolean;
  models: OnlineModel[];
}

export type ServerKind = "llamacpp" | "vllm" | "other";

export interface ModelServer {
  server_id: string;
  address: string;
  label: string;
  configured: boolean;
  key_hint: string | null;
  outside: string | null;
  kind: ServerKind | null;
  version: string | null;
  state: string;
  problem: string | null;
  models: OnlineModel[];
}

export interface ModelServers {
  servers: ModelServer[];
  custom: boolean;
}

export interface Domain {
  domain: string;
  note: string;
  added_by: string | null;
  added_at: string | null;
  fixed: boolean;
}

export interface Network {
  domains: Domain[];
  editable: boolean;
  offline: boolean;
}

export type ChannelKind = "slack" | "teams" | "webhook";

export interface Channel {
  channel_id: string;
  kind: ChannelKind;
  label: string;
  host: string;
  project_scope: string | null;
  when_to_send: "incidents" | "all";
  with_detail: boolean;
  signed: boolean;
  last: { status: string; problem: string | null; at: string } | null;
}

export interface NewChannel {
  kind: ChannelKind;
  address: string;
  label: string;
  when: "incidents" | "all";
  detail: boolean;
  allow_domain: boolean;
}

export type DownloadState = "queued" | "downloading" | "verifying" | "complete" | "failed" | "cancelled";

export interface Download {
  download_id: string;
  name: string;
  state: DownloadState;
  phase: string;
  total_bytes: number;
  completed_bytes: number;
  percent: number;
  speed_bps: number;
  eta_s: number | null;
  error: string | null;
}

export interface Check {
  check_id: string;
  label: string;
  passed: boolean;
  detail: string;
}

export interface VerificationResult {
  name: string;
  digest: string;
  ollama_version: string | null;
  passed: boolean;
  tokens_per_second: number | null;
  checks: Check[];
}

export interface VerificationJob {
  verification_id: string;
  name: string;
  state: "running" | "done" | "error";
  result?: VerificationResult;
  error?: string;
}

export interface BrowseItem {
  source: "ollama" | "huggingface";
  name?: string;
  repo?: string;
  title: string;
  tag?: string;
  size_gb?: number | null;
  downloads?: number;
  likes?: number;
  fit?: Fit | null;
  verified: boolean;
  summary?: string;
  updated?: string | null;
  /** Billions of parameters of each size it comes in. */
  parameters_b?: number[];
  abilities?: string[];
  /** Whether at least one size runs on this computer. Null when its sizes are not known. */
  fits?: boolean | null;
}

export type BrowseSort = "downloads" | "likes" | "updated";

export interface SetupStatus {
  eval_locked: boolean;
  offline: boolean;
  needs_setup: boolean;
  needs_account?: boolean;
}

export interface SetupState {
  step: number;
  model_name: string | null;
  completed: boolean;
}
