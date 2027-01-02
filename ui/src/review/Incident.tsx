import { ArrowLeft, ArrowUpRight } from "lucide-react";
import { useEffect, useState } from "react";
import { call, isActive, type IncidentDetail, type Pack } from "../api";
import { Spinner } from "../components/Spinner";
import type { Section } from "../shell/routes";
import { raisedFrom } from "../sources";
import { Page } from "../shell/Page";
import { briefFor } from "./brief";
import { Decision, IncidentActions } from "./Decision";
import { Progress } from "./Progress";

export function Incident({ incidentId, section, reviewer, editor }: { incidentId: string; section: Section; reviewer: boolean; editor: boolean }) {
  const [detail, setDetail] = useState<IncidentDetail | null>(null);
  const [pack, setPack] = useState<Pack | null>(null);
  const [revision, setRevision] = useState<number | null>(null);
  const [version, refresh] = useState(0);
  const [error, setError] = useState(false);
  const [notice, setNotice] = useState("");
  useEffect(() => {
    let live = true;
    let timer: number;
    let last = "";
    async function load() {
      try {
        const d = await call<IncidentDetail>("/incidents/" + incidentId);
        const rev = revision ?? d.current_revision;
        const key = [rev, d.status, d.review_status].join("/");
        if (key !== last) {
          const next = rev && (revision || !isActive(d.status)) ? await call<Pack>(`/incidents/${incidentId}/packages/${rev}`) : null;
          if (live) {
            setPack(next);
            setDetail(d);
            last = key;
          }
        }
        if (live) setError(false);
      } catch {
        if (live) setError(true);
      }
      if (live) timer = window.setTimeout(() => void load(), 2000);
    }
    void load();
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [incidentId, revision, version]);
  const reload = (said = "") => {
    setNotice(said);
    setPack(null);
    setDetail(null);
    setRevision(null);
    refresh((x) => x + 1);
  };
  const raised = raisedFrom(detail?.signals);
  const severity = pack?.observation.severity.level;
  return (
    <Page
      className="incident-page"
      title={pack ? briefFor(pack).component : detail && isActive(detail.status) ? "Investigating" : (detail?.asset ?? "Incident")}
      back={
        <a className="icon-btn" href="#/" aria-label="Back to incidents" title="Back to incidents">
          <ArrowLeft size={16} aria-hidden="true" />
        </a>
      }
      badge={
        severity && (
          <span className={`sev ${severity}`}>
            <span className="unseen">Severity </span>
            {severity}
          </span>
        )
      }
      actions={
        <>
          {(detail?.revisions.length ?? 0) > 1 && detail && (
            <select
              aria-label="Package revision"
              value={revision ?? ""}
              onChange={(e) => {
                setPack(null);
                setRevision(Number(e.target.value) || null);
              }}
            >
              <option value="">Revision {detail.current_revision} (latest)</option>
              {detail.revisions
                .filter((x) => x !== detail.current_revision)
                .map((x) => (
                  <option key={x} value={x}>
                    Revision {x}
                  </option>
                ))}
            </select>
          )}
          {pack && <IncidentActions pack={pack} />}
        </>
      }
    >
      {raised && (
        <p className="crumb">
          {raised.link ? (
            <a href={raised.link} target="_blank" rel="noreferrer noopener">
              Raised from {raised.name} <ArrowUpRight size={13} aria-hidden="true" />
            </a>
          ) : (
            <span>Raised from {raised.name}</span>
          )}
        </p>
      )}
      {error && <p role="alert" className="callout">This incident could not be refreshed. Trying again…</p>}
      {notice && <p role="alert" className="callout">{notice}</p>}
      {revision && <p role="status" className="callout plain">You are reading an earlier revision. Decisions are recorded on the latest one.</p>}
      {((!detail && !error) || (detail && !pack && !isActive(detail.status) && detail.status !== "failed")) && <Spinner label="Loading incident" />}
      {!revision && detail && isActive(detail.status) && detail.active_run_id && <Progress runId={detail.active_run_id} asset={detail.asset} />}
      {detail?.status === "failed" && (
        <p className="callout">
          The investigation failed before it reached a conclusion.{" "}
          {detail.active_run_id && <a href={`/api/v1/runs/${detail.active_run_id}/trace`}>Open the trace</a>}
        </p>
      )}
      {pack && (
        <Decision
          key={pack.identity.revision}
          pack={pack}
          section={section}
          reload={reload}
          canEdit={editor}
          canReview={reviewer && !error && !revision && detail?.status === "awaiting_review"}
        />
      )}
    </Page>
  );
}
