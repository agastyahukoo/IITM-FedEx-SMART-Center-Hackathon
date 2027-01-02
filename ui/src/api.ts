export interface Session {
  username: string;
  role: string;
  csrf_token: string;
  default_password?: boolean;
  default_accounts?: string[];
  idle_minutes?: number;
  federated?: boolean;
}

export interface LoginInfo {
  mode: "local" | "sso" | "both";
  demo_hint: string | null;
  sso_label: string | null;
}

export const EXPIRED_EVENT = "tracer:session-expired";

export interface IncidentRow {
  incident_id: string;
  environment: string;
  status: string;
  asset: string | null;
  severity: string | null;
  failure_class: string | null;
  component?: string | null;
  headline?: string | null;
  signal_count: number;
  first_observed: string | null;
  deadline: string | null;
  stage: string | null;
  review_status: string;
  review_subject?: "recommendation" | "assessment" | null;
  recorded?: { outcome: "proposed" | "withheld" | "none"; note: string };
  current_revision: number | null;
}

export interface IncidentPage {
  items: IncidentRow[];
  next_cursor: string | null;
  all_count: number;
  pending_count: number;
  active_count: number;
  recorded?: boolean;
}

export interface IncidentDetail extends IncidentRow {
  latest_event_seq: number;
  active_run_id: string | null;
  revisions: number[];
  signals?: RaisedBy[];
}

export interface RaisedBy {
  source: string;
  link: string | null;
}

export interface Bundle {
  bundle_handle: string;
  label: string;
  environment: string;
  alert_rule: string | null;
  alert_asset: string | null;
}

export interface Project {
  project: string;
  monitored: boolean;
  checked_at: string | null;
  note: string | null;
}

export interface TraceEvent {
  seq: number;
  ts: string;
  stage: string;
  type: string;
  payload: Record<string, unknown>;
}

export interface Evidence {
  evidence_id: string;
  source_type: string;
  capability: string;
  event_time: string | null;
  origin_key: string;
  values?: Record<string, unknown>;
  revision: string | null;
  excerpt: string | null;
  excerpt_omitted_reason: string | null;
  locator: Record<string, unknown>;
  redactions: string[];
  flags: Record<string, unknown>[];
}

export interface ConnectedSource {
  name: string;
  provider: string;
  outcome: string;
  observed_at: string;
  records: number;
  requests: number;
  retries: number;
  newest_record_at: string | null;
  stale: boolean;
}

export interface Claim {
  claim_id: string;
  statement: string;
  status: "established" | "inferred" | "rejected";
  supporting_ids: string[];
  conflicting_ids?: string[];
  relation: string;
  origin?: string;
}

export interface Hypothesis {
  hypothesis_id: string;
  mechanism: string;
  status: string;
  description: string;
  evidence_for: string[];
  evidence_against: string[];
  closure_reason: string | null;
  relation?: string;
  related_to?: string | null;
  separating_check?: string | null;
}

export interface Impact {
  asset: string;
  status: string;
  reason: string;
  evidence_ids: string[];
}

export interface Pack {
  fingerprint: string;
  identity: {
    incident_id: string;
    run_id: string;
    revision: number;
    environment: string;
    data_cutoff: string;
    what_changed: Record<string, string[]> | null;
    degraded: boolean;
    degraded_reasons: string[];
    reasoning?: "rules_only" | "model";
    follow_up_question?: string | null;
    follow_up_answer?: string | null;
    follow_up_basis?: string | null;
    parent_revision?: number | null;
    input_source?: { mode: string; snapshot: string | null; collected_at: string | null; files: number; digest: string | null; sources?: ConnectedSource[] };
  };
  observation: {
    trigger: string;
    verdict: string;
    verdict_reason: string;
    severity: {
      level: string;
      rule: string;
      evidence_ids: string[];
      provisional?: boolean;
      factors?: { name: string; finding: string; raises: boolean; recorded: boolean; evidence_ids: string[] }[];
    };
    locations: {
      alerting_asset: string | null;
      first_failing_component: string | null;
      first_failing_time: string | null;
    };
    alerts: { rule: string; grouping_reason: string; fired_at: string; evidence_ids: string[] }[];
    other_alerts?: { rule: string; grouping_reason: string; fired_at: string; evidence_ids: string[] }[];
    separate_issues?: { text: string; evidence_ids: string[] }[];
    trigger_evidence_ids: string[];
    lateness: { due_at?: string; minutes_past_deadline?: number; derivation_id?: string };
  };
  diagnosis: {
    failure_class: string;
    cause_grade: string;
    root_cause_statement: string;
    grade_reasons: string[];
    causal_links: {
      order: number;
      claim_id: string;
      statement: string;
      status: string;
      supporting_ids: string[];
      counterevidence_ids: string[];
      reversing_evidence: string;
    }[];
    claims: Claim[];
    missing_checks: string[];
    open_questions: string[];
    leads?: { explanation: string; reason: string; check: string; evidence_ids: string[] }[];
    narrative?: { text: string; cites: string[]; source: "model" | "rules"; wording?: "claims" | "model" }[];
  };
  ai_contribution?: {
    model_enabled: boolean;
    model_name: string;
    statement: string;
    roles: {
      role: string;
      status: string;
      summary: string;
      accepted: number;
      rejected: number;
      decision?: {
        checks: string[];
        result_ids: string[];
        reason: string | null;
        effect: string;
        attempts?: Attempt[];
        suggestions?: { key: string; check: string; capability: string; resource: string; outcome: string; reason: string }[];
      };
    }[];
  };
  knowledge?: {
    confirmed: { text: string; evidence_ids: string[] }[];
    inferred: { text: string; evidence_ids: string[] }[];
    assumed: string[];
    evidence_available: Record<string, number>;
    evidence_unavailable: string[];
  };
  investigation: {
    dependencies?: {
      centre: string | null;
      upstream: Dependency[];
      downstream: Dependency[];
      propagation: { order: number; component: string; what: string; time: string | null; evidence_ids: string[] }[];
      note: string;
    };
    impact: Impact[];
    edges: { from_handle: string; to_handle: string; verification: string; evidence_ids: string[] }[];
    coverage_gaps: string[];
    coverage_notes?: string[];
    stop_reason: string | null;
    skipped_checks: string[];
    loops: { unresolved_question: string; read_requested: string; result: string }[];
    observed_differences: { attribute: string; healthy: unknown; failing: unknown }[];
    hypotheses: Hypothesis[];
    timeline: { time: string; kind: string; label: string; evidence_ids: string[] }[];
    history_hints?: PastIncident[];
  };
  evidence: {
    records: Evidence[];
    derivations: { derivation_id: string; kind: string; inputs: string[]; method: string; result: unknown }[];
  };
  recommendation: {
    description: string;
    phase_note: string | null;
    status: string;
    target: string | Record<string, string | number>;
    advice_grade: string | null;
    before_after: string | null;
    proposed_change?: ProposedChange | null;
    validation: string[];
    risks: string[];
    rollback: string;
    prerequisites: string[];
    affected_components?: { name: string; effect: string; evidence_ids: string[] }[];
    stop_conditions?: string[];
    decision?: { outcome: string; playbook: string; reasons: string[]; premises: Premise[] } | null;
    acceptance?: {
      stage: "before" | "after";
      question: string;
      expected: string;
      known: boolean;
      if_not: string;
      evidence_ids: string[];
    }[];
    rehearsal?: Rehearsal | null;
    exposure?: {
      target: string;
      starts_at: string[];
      assets: {
        name: string;
        asset_type: string;
        criticality: string;
        distance: number;
        state: "hurt" | "at_risk" | "healthy" | "unknown";
        effect: string;
        evidence_ids: string[];
      }[];
      reached: number;
      truncated: boolean;
      unknown: string[];
    } | null;
    assumptions: string[];
    withheld_reason: string | null;
    evidence_ids: string[];
    owner: string | null;
  };
  run_declaration: {
    model_name: string;
    model_calls: number;
    model_calls_completed?: number;
    model_calls_failed?: number;
    tokens: Record<string, number>;
    elapsed_s: number;
    resources?: Record<string, number>;
    source_calls: Record<string, number>;
    denials: number;
    prompt_versions?: Record<string, string>;
  };
  review: {
    reviewer_reference?: string;
    decided_at?: string;
    decision_state: string;
    reason?: string | null;
    question?: string | null;
    follow_up_run_id?: string | null;
    subject?: { kind: "recommendation" | "assessment"; text: string; approve_label: string } | null;
    outcome?: string;
    resolution?: string | null;
    brief?: Brief | null;
  };
  challenge?: Challenge | null;
  prevention?: Prevention | null;
}

export interface Attempt {
  number: number;
  purpose: string;
  status: string;
  trigger: string | null;
  trigger_evidence: string[];
  default_choice: string | null;
  model_choice: string | null;
  rule_rank: number | null;
  rival: string | null;
  cited_evidence: string[];
  disproved_by: string | null;
  returned_evidence: string[];
  verdict: string | null;
  consequence: string;
  rejected: string[];
  fallback_reason: string | null;
  latency_s: number | null;
  calls: number;
  input_tokens: number | null;
  output_tokens: number | null;
}

export interface Rehearsal {
  status: "confirmed" | "runs" | "fails" | "differs" | "not_reproduced" | "unavailable";
  summary: string;
  reproduced: boolean;
  recorded_error: string | null;
  steps: { step: "before" | "now" | "changed"; title: string; ran: boolean; outcome: string; columns: string[]; rows: number | null }[];
  assumptions: string[];
  evidence_ids: string[];
  engine: string | null;
}

export interface Prevention {
  kind: string;
  rule: string;
  runs: string;
  summary: string;
  caught_at: string;
  lead_minutes: number;
  before: string;
  quiet: number;
  false_alarms: number;
  readings: { time: string; label: string; fires: boolean; evidence_ids: string[] }[];
  limits: string[];
  evidence_ids: string[];
}

export interface BriefPoint {
  text: string;
  evidence_ids: string[];
}

export interface Brief {
  component: string;
  consequence: BriefPoint;
  cause: string;
  response: string;
  proposed: boolean;
  cause_confidence: string;
  advice_confidence: string | null;
  objection: BriefPoint;
  blocker: BriefPoint | null;
  decisive: { evidence_id: string; text: string; why: string } | null;
}

export interface Premise {
  premise_id: string;
  stage: "before_proposing" | "before_applying";
  question: string;
  result: string;
  finding: string;
  needed: string | null;
  evidence_ids: string[];
  conflicting_ids: string[];
}

export interface Scenario {
  scenario_id: string;
  role: "change_proof" | "diagnosis_proof" | "control";
  excluded: { label: string; origins: string[]; evidence_ids: string[]; derivation_ids: string[] };
  diagnosis: "cause_supported" | "cause_needs_evidence" | "outside_scope";
  cause_grade: string;
  proposal: "still_supported" | "withheld" | "cannot_assess";
  changed_premises: {
    premise_id: string;
    question: string;
    before: string;
    after: string;
    finding: string;
    needed: string | null;
    evidence_ids: string[];
  }[];
  remaining_ids: string[];
  lost_statements: string[];
  kept_statements: string[];
  request: string | null;
  explanation: string;
}

export interface Challenge {
  status: "available" | "unavailable";
  reason: string | null;
  policy_version: string;
  cause_grade: string;
  premises_checked: number;
  scenarios: Scenario[];
  limitations: string[];
  runtime_ms: number;
  source_reads: number;
  model_calls: number;
}

export interface Dependency {
  component: string;
  component_type: string;
  distance: number;
  condition: string;
  evidence_ids: string[];
}

export interface ProposedChange {
  kind: string;
  label: string;
  diff: string;
  basis: string;
  repository: string | null;
  file: string | null;
  line: number | null;
  revision: string | null;
  resource: string | null;
  setting: string | null;
  evidence_ids: string[];
}

export interface PastIncident {
  incident_id: string;
  summary: string;
  failure_class: string | null;
  closed_at: string | null;
  source: string;
  evidence_id: string | null;
  similarity: string[];
}

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly body: unknown,
  ) {
    super(`request failed with ${status}`);
  }
}

let csrf = "";

export function setCsrf(token: string): void {
  csrf = token;
}

export type Answer = (method: string, path: string, body: unknown, real: () => Promise<unknown>) => Promise<unknown>;

let stand: Answer | null = null;

/** While the first setup is shown again, something else answers in place of the server. */
export function rehearse(answer: Answer | null): void {
  stand = answer;
}

export const rehearsing = () => stand !== null;

export function call<T>(path: string, init: RequestInit = {}): Promise<T> {
  if (!stand) return send<T>(path, init);
  const body: unknown = typeof init.body === "string" ? JSON.parse(init.body) : undefined;
  return stand(init.method ?? "GET", path, body, () => send(path, init)) as Promise<T>;
}

async function send<T>(path: string, init: RequestInit): Promise<T> {
  const headers = new Headers(init.headers);
  if (init.body) headers.set("Content-Type", "application/json");
  if (init.method && init.method !== "GET") headers.set("X-CSRF-Token", csrf);
  const response = await fetch(`/api/v1${path}`, { ...init, headers, credentials: "same-origin" });
  const body: unknown = await response.json().catch(() => null);
  if (response.status === 401 && !path.startsWith("/auth/")) window.dispatchEvent(new Event(EXPIRED_EVENT));
  if (!response.ok) throw new ApiError(response.status, body);
  return body as T;
}

export function idempotencyKey(): string {
  return crypto.randomUUID();
}

export function gradeClass(grade: string): string {
  return grade === "High" ? "grade-high" : grade === "Medium" ? "grade-medium" : "grade-low";
}

export function isActive(status: string): boolean {
  return status === "queued" || status === "investigating";
}
