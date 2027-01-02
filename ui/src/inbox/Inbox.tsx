import { ChevronRight, FolderOpen, Search } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { call, isActive, type IncidentPage, type IncidentRow, type Project, type Session } from "../api";
import { Spinner } from "../components/Spinner";
import { Page } from "../shell/Page";
import { moment, pretty } from "../review/text";
import { GettingStarted } from "./GettingStarted";
import { Report, Watching } from "./Report";
import { rowStatus } from "./status";

const VIEWS = [
  { id: "all", label: "All", count: "all_count" },
  { id: "pending", label: "Awaiting review", count: "pending_count" },
  { id: "active", label: "Investigating", count: "active_count" },
] as const;

function aboutRow(r: IncidentRow): string {
  const place = r.component && r.component !== r.asset ? `${r.component}, seen at ${r.asset}` : r.headline ? r.asset : null;
  const kind = r.failure_class ?? (isActive(r.status) ? "Cause not known yet" : r.headline ? null : r.status);
  const where = r.environment !== "unknown" ? r.environment : null;
  const signals = r.signal_count > 1 ? `${r.signal_count} signals` : null;
  return [place, kind && pretty(kind), r.recorded?.note ?? where, signals].filter(Boolean).join(" · ");
}

function Row({ row: r, open }: { row: IncidentRow; open: (id: string) => void }) {
  const status = rowStatus(r);
  return (
    <li>
      <button className={r.recorded ? "incident replayed" : "incident"} onClick={() => open(r.incident_id)}>
        <span>
          {r.severity && (
            <span className={`sev ${r.severity}`}>
              <span className="unseen">Severity </span>
              {r.severity}
            </span>
          )}
        </span>
        <span className="what">
          <strong>{r.headline || r.asset || r.incident_id}</strong>
          <small>{aboutRow(r)}</small>
        </span>
        <time dateTime={r.first_observed ?? undefined}>{moment(r.first_observed)}</time>
        <span className={`tag ${status.tone}`}>{status.label}</span>
        <ChevronRight size={16} aria-hidden="true" />
      </button>
    </li>
  );
}

export function Inbox({ session, open }: { session: Session; open: (id: string) => void }) {
  const [rows, setRows] = useState<IncidentRow[]>([]);
  const [projects, setProjects] = useState<Project[]>([]);
  const [query, setQuery] = useState("");
  const [view, setView] = useState<(typeof VIEWS)[number]["id"]>("all");
  const [page, setPage] = useState<IncidentPage | null>(null);
  const [extended, setExtended] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState("");
  const moreRequest = useRef<AbortController | null>(null);
  const endpoint = new URLSearchParams({ view, search: query }).toString();
  useEffect(() => () => moreRequest.current?.abort(), [endpoint]);
  useEffect(() => {
    if (extended) return;
    let live = true;
    let timer: number;
    async function load() {
      try {
        const [found, watched] = await Promise.all([call<IncidentPage>(`/incidents/page?${endpoint}`), call<Project[]>("/projects")]);
        if (live) {
          setRows(found.items);
          setPage(found);
          setProjects(watched);
          setError("");
        }
      } catch {
        if (live) setError("The queue could not be refreshed. Check your connection or sign in again.");
      }
      if (live) timer = window.setTimeout(() => void load(), 2000);
    }
    void load();
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [endpoint, extended]);
  const loadMore = async () => {
    if (!page?.next_cursor || loadingMore) return;
    setLoadingMore(true);
    setExtended(true);
    const request = new AbortController();
    moreRequest.current = request;
    const params = new URLSearchParams(endpoint);
    params.set("cursor", page.next_cursor);
    try {
      const next = await call<IncidentPage>(`/incidents/page?${params}`, { signal: request.signal });
      setRows((old) => [...old, ...next.items.filter((row) => !old.some((item) => item.incident_id === row.incident_id))]);
      setPage(next);
    } catch {
      if (!request.signal.aborted) setError("More incidents could not be loaded.");
    } finally {
      setLoadingMore(false);
    }
  };
  const narrow = (next: () => void) => {
    setExtended(false);
    next();
  };
  const member = session.role !== "none";
  const empty = page !== null && page.all_count === 0;
  const browse = (
    <a className={empty ? "btn primary" : "btn"} href="#/cases">
      <FolderOpen size={16} aria-hidden="true" />
      Run a recorded case
    </a>
  );
  return (
    <Page
      title="Incidents"
      actions={
        member && (
          <>
            {!empty && browse}
            <Report projects={projects} open={open} />
          </>
        )
      }
    >
      <Watching projects={projects} />
      {error && <p role="alert" className="callout">{error}</p>}
      {!page && !error && <Spinner label="Loading incidents" />}
      {page && (
        <>
          <GettingStarted role={session.role} incidents={page.all_count} />
          {!empty && (
            <>
              <div className="filters">
                {!page.recorded && (
                  <div className="segment" role="group" aria-label="Show">
                    {VIEWS.map((v) => (
                      <button key={v.id} aria-pressed={view === v.id} onClick={() => narrow(() => setView(v.id))}>
                        {v.label} <small>{page[v.count]}</small>
                      </button>
                    ))}
                  </div>
                )}
                <label className="search">
                  <Search size={16} aria-hidden="true" />
                  <input type="search" aria-label="Search incidents" value={query} onChange={(e) => narrow(() => setQuery(e.target.value))} placeholder="Search asset, severity or cause" />
                </label>
              </div>
              {rows.length > 0 ? (
                <ul className="queue" aria-label="Incident queue, most urgent first">
                  {rows.map((r) => (
                    <Row key={r.incident_id} row={r} open={open} />
                  ))}
                </ul>
              ) : (
                <div className="blank">
                  <h2>No incident matches</h2>
                  <button
                    className="btn small"
                    onClick={() =>
                      narrow(() => {
                        setView("all");
                        setQuery("");
                      })
                    }
                  >
                    Clear the search and filter
                  </button>
                </div>
              )}
              {page.next_cursor && (
                <button className="btn small more" onClick={() => void loadMore()} disabled={loadingMore}>
                  {loadingMore ? "Loading…" : "Load more"}
                </button>
              )}
            </>
          )}
          {empty && (
            <div className="blank">
              <h2>No incidents yet</h2>
              <p>When an alert arrives, Tracer investigates it and lists the result here.{member && " To see one now, run a recorded case."}</p>
              {member && browse}
            </div>
          )}
        </>
      )}
    </Page>
  );
}
