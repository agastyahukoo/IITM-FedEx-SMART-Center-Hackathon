import type { ConnectedSource, RaisedBy } from "./api";

export interface SourcePlace {
  connector: string;
  provider: string;
  resource: string;
  id: string;
  observed_at: string;
  url: string | null;
}

const said = (value: unknown) => (typeof value === "string" ? value : "");

export function sourcePlace(locator: Record<string, unknown>): SourcePlace | null {
  const place = locator.source;
  if (typeof place !== "object" || place === null) return null;
  const held = place as Record<string, unknown>;
  if (!said(held.connector)) return null;
  const url = said(held.url);
  return {
    connector: said(held.connector),
    provider: said(held.provider),
    resource: said(held.resource),
    id: said(held.id),
    observed_at: said(held.observed_at),
    url: url.startsWith("https://") ? url : null,
  };
}

const STATES: Record<string, string> = {
  ok: "read",
  empty: "nothing found",
  partial: "read in part",
  pagination_incomplete: "read in part",
  denied: "access denied",
  timeout: "no answer in time",
  unavailable: "not available",
};

export function sourceSummary(sources: ConnectedSource[] | undefined): string {
  return (sources ?? [])
    .map((s) => `${s.name}: ${STATES[s.outcome] ?? s.outcome}${s.stale ? ", out of date" : ""}`)
    .join(" · ");
}

const CHANNELS: Record<string, string> = { pagerduty: "PagerDuty", slack: "Slack", teams: "Teams" };

export function raisedFrom(signals: RaisedBy[] | undefined): { name: string; link: string | null } | null {
  const first = signals?.find((s) => s.source in CHANNELS);
  if (!first) return null;
  const link = first.link ?? "";
  return { name: CHANNELS[first.source] ?? first.source, link: link.startsWith("https://") ? link : null };
}
