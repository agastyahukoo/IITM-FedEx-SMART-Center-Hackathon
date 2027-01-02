import type { IncidentDetail, IncidentPage, Session } from "../../ui/src/api";
import type { ReplayCase } from "./library";

export const API = "/api/v1";
export const READER: Session = { username: "Offline replay", role: "none", csrf_token: "" };

export interface Refusal {
  method: string;
  path: string;
}

const OUTCOMES: Record<string, "proposed" | "withheld"> = {
  proposed_not_applied: "proposed",
  withheld_pending_evidence: "withheld",
};

function row(entry: ReplayCase): IncidentDetail {
  const { identity, observation, diagnosis, recommendation, review } = entry.pack;
  const asset = observation.locations.alerting_asset ?? identity.incident_id;
  return {
    incident_id: identity.incident_id,
    environment: identity.environment,
    status: "awaiting_review",
    asset,
    component: observation.locations.first_failing_component,
    headline: entry.title,
    severity: observation.severity.level,
    failure_class: diagnosis.failure_class,
    signal_count: observation.alerts.length,
    first_observed: observation.alerts[0]?.fired_at ?? null,
    deadline: null,
    stage: null,
    review_status: review.decision_state,
    recorded: {
      outcome: OUTCOMES[recommendation.status] ?? "none",
      note: recommendation.withheld_reason ?? (entry.model ? `Recorded with ${entry.model} on ${entry.recorded_at.slice(0, 10)}` : recommendation.description),
    },
    review_subject: review.subject?.kind ?? null,
    current_revision: identity.revision,
    latest_event_seq: entry.events.at(-1)?.seq ?? 0,
    active_run_id: identity.run_id,
    revisions: [identity.revision],
  };
}

const reply = (body: unknown, status = 200): Response =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

function queue(cases: ReplayCase[], params: URLSearchParams): IncidentPage {
  const wanted = (params.get("search") ?? "").trim().toLowerCase();
  const rows = cases.map(row);
  const shown = rows.filter((r) =>
    [r.headline, r.component, r.asset, r.recorded?.note, r.severity, r.failure_class, r.environment, r.incident_id].join(" ").toLowerCase().includes(wanted),
  );
  return { items: shown, next_cursor: null, all_count: rows.length, pending_count: 0, active_count: 0, recorded: true };
}

export function textOf(cases: ReplayCase[], path: string): { title: string; text: string } | null {
  for (const { pack, files, title } of cases) {
    const base = `${API}/incidents/${pack.identity.incident_id}/packages/${pack.identity.revision}`;
    const run = `${API}/runs/${pack.identity.run_id}`;
    const found = {
      [base]: ["JSON package", files.json],
      [`${base}/report.md`]: ["Report", files.markdown],
      [`${run}/trace`]: ["Trace", files.trace],
      [`${run}/usage`]: ["Usage", files.usage],
    }[path];
    if (found) return { title: `${title} · ${found[0]}`, text: found[1]! };
  }
  return null;
}

export function replay(cases: ReplayCase[], refused: Refusal[] = []) {
  return async (input: RequestInfo | URL, init: RequestInit = {}): Promise<Response> => {
    const asked = input instanceof Request ? input : null;
    const method = (init.method ?? asked?.method ?? "GET").toUpperCase();
    const target = asked?.url ?? String(input);
    if (!target.startsWith(`${API}/`)) {
      refused.push({ method, path: target });
      throw new TypeError("the offline replay makes no network request");
    }
    const url = new URL(target, "http://replay.invalid");
    const path = url.pathname.slice(API.length);
    if (method !== "GET") {
      refused.push({ method, path });
      return reply({ detail: "the offline replay records nothing" }, 403);
    }
    if (path === "/auth/me") return reply(READER);
    if (path === "/bundles" || path === "/projects") return reply([]);
    if (path === "/incidents/page") return reply(queue(cases, url.searchParams));
    for (const entry of cases) {
      const { incident_id: incident, run_id: run, revision } = entry.pack.identity;
      if (path === `/incidents/${incident}`) return reply(row(entry));
      if (path === `/incidents/${incident}/packages/${revision}`) return reply(entry.pack);
      if (path === `/runs/${run}/events`) {
        const after = Number(url.searchParams.get("after_seq") ?? 0);
        return reply(entry.events.filter((e) => e.seq > after).slice(0, 500));
      }
    }
    return reply({ detail: "not part of the offline replay" }, 404);
  };
}
