import { useEffect, useState } from "react";
import {
  ApiError,
  call,
  idempotencyKey,
  isActive,
  setCsrf,
  type Bundle,
  type IncidentDetail,
  type IncidentRow,
  type Pack,
  type Project,
  type ProposedChange,
  EXPIRED_EVENT,
  type Session,
  type TraceEvent,
} from "./api";
import type { SetupStatus } from "./models/types";
import { Spinner } from "./components/Spinner";
import { modelsApi } from "./models/api";
import { ModelsPage, ReadOnlyModel } from "./models/ModelsPage";
import { Header } from "./shell/Header";
import { Account, DefaultPasswordBanner } from "./shell/Account";
import { Login } from "./shell/Login";
import { useHashRoute } from "./shell/useHashRoute";
import { Wizard } from "./onboarding/Wizard";
import { Report, Watching } from "./inbox/Report";
import { behindCause } from "./review/cause";
import { Known, Neighbours, Severity, StepList, Steps, Travelled } from "./review/Views";

import * as Dialog from "@radix-ui/react-dialog";
import {
  ArrowLeft,
  ArrowRight,
  ArrowUpRight,
  Check,
  ChevronRight,
  CircleDashed,
  Clock3,
  FileJson,
  FileText,
  FolderOpen,
  Inbox as Tray,
  ListFilter,
  Search,
  ShieldCheck,
  X,
} from "lucide-react";

const tabs = [
  "Findings",
  "Proposal",
  "Impact",
  "Steps",
  "Hypotheses",
  "Evidence",
  "Timeline",
  "Run",
] as const;
const pretty = (s: string) => s.replaceAll("_", " ");
const STANDING = ["supported", "open", "unresolved", "weakened", "rejected"];
const ranked = <T extends { status: string }>(hypotheses: T[]) =>
  [...hypotheses].sort((a, b) => STANDING.indexOf(a.status) - STANDING.indexOf(b.status));
const sentence = (s: string) => (s.charAt(0).toUpperCase() + s.slice(1)).replace(/\.$/, "");
const time = (s?: string | null) => (s ? new Date(s).toISOString().slice(0, 16).replace("T", " ") : "—");
const decisionName = (v: string) =>
  ({ pending: "Awaiting review", approve: "Approved", reject: "Rejected", request_more: "Follow-up" })[v] ??
  pretty(v);
const LISTED = /^(evidence|gaps|questions)_/;

function Lines({ items }: { items: string[] }) {
  return items.length ? (
    <ul>
      {items.map((s, i) => (
        <li key={i}>{s}</li>
      ))}
    </ul>
  ) : null;
}
function Diff({ change }: { change: ProposedChange }) {
  const place = [change.repository, change.file, change.line ? "line " + change.line : null, change.file ? null : change.resource]
    .filter(Boolean)
    .join(" · ");
  return (
    <figure className="diff" aria-label="Proposed change, not applied">
      <figcaption>
        <strong>{change.label}</strong>
        <span>{place}</span>
      </figcaption>
      <pre>
        {change.diff.split("\n").map((line, n) => (
          <span key={n} className={line.startsWith("+") ? "add" : line.startsWith("-") ? "del" : undefined}>
            {line + "\n"}
          </span>
        ))}
      </pre>
    </figure>
  );
}
function Inbox({ session, open }: { session: Session; open: (id: string) => void }) {
  const [rows, setRows] = useState<IncidentRow[]>([]);
  const [bundles, setBundles] = useState<Bundle[]>([]);
  const [projects, setProjects] = useState<Project[]>([]);
  const [query, setQuery] = useState("");
  const [view, setView] = useState("All");
  const [ready, setReady] = useState(false);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  useEffect(() => {
    let live = true,
      timer: number;
    async function load() {
      try {
        const [r, b, p] = await Promise.all([
          call<IncidentRow[]>("/incidents"),
          call<Bundle[]>("/bundles"),
          call<Project[]>("/projects"),
        ]);
        if (live) {
          setRows(r);
          setBundles(b);
          setProjects(p);
          setReady(true);
          setError("");
        }
      } catch {
        if (live) setError("Could not refresh the queue. Check your connection or sign in again.");
      }
      if (live) timer = window.setTimeout(load, 2000);
    }
    void load();
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, []);
  const run = async (handle: string) => {
    if (busy) return;
    setBusy(handle);
    try {
      open((await call<{ incident_id: string }>(`/bundles/${handle}/runs`, { method: "POST" })).incident_id);
    } catch {
      setBusy("");
      setError("Could not start this bundle. Check its manifest and source mapping.");
    }
  };
  const picker = view === "Bundles" || (!rows.length && view === "All");
  const pending = rows.filter((r) => r.review_status === "pending");
  const live = rows.filter((r) => isActive(r.status));
  const select = (s: string) => {
    setView(s);
    setQuery("");
  };
  const matches = (...values: unknown[]) =>
    values.join(" ").toLowerCase().includes(query.trim().toLowerCase());
  const filtered = (view === "Pending" ? pending : view === "Active" ? live : rows).filter((r) =>
    matches(r.asset, r.incident_id, r.environment, r.failure_class, r.severity, r.status, r.review_status),
  );
  const options = bundles.filter((b) => matches(b.label, b.alert_asset, b.alert_rule, b.environment));
  return (
    <main className="desk">
      <div className="heading">
        <div>
          <div className="kicker">Investigation workspace</div>
          <h1>Incidents</h1>
          <Watching projects={projects} />
        </div>
        {session.role !== "none" && (
          <div className="actions">
            <Report projects={projects} open={open} />
            <button className="bright" onClick={() => select(picker && rows.length ? "All" : "Bundles")}>
              <FolderOpen size={16} />
              {picker && rows.length ? "Back to queue" : "Browse bundles"}
            </button>
          </div>
        )}
      </div>
      {error && (
        <p role="alert" className="warn">
          {error}
        </p>
      )}
      {!ready ? (
        <Spinner label="Loading incidents" />
      ) : (
        <>
          <div className="stats">
            {[
              ["All", rows.length, "All incidents", Tray],
              ["Pending", pending.length, "Awaiting review", Clock3],
              ["Active", live.length, "Investigating", CircleDashed],
            ].map(([key, count, label, Icon]) => {
              const Symbol = Icon as typeof Tray;
              return (
                <button key={String(key)} aria-pressed={view === key} onClick={() => select(String(key))}>
                  <span>
                    <Symbol size={16} />
                    {String(label)}
                  </span>
                  <strong>{Number(count)}</strong>
                </button>
              );
            })}
          </div>
          <section className="panel">
            <div className="tools">
              <h2>
                {picker ? "Evaluation bundles" : "Incident queue"}{" "}
                <small>{picker ? options.length : filtered.length}</small>
              </h2>
              <label className="search">
                <Search size={16} />
                <input
                  type="search"
                  aria-label="Search"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder={picker ? "Search bundles or assets" : "Search asset, severity or class"}
                />
              </label>
            </div>
            {picker ? (
              <>
                {!rows.length && (
                  <p className="hint">
                    Choose a recorded bundle to start your first read-only investigation.
                  </p>
                )}
                {options.map((b) => (
                  <div className="entry bundle" key={b.bundle_handle}>
                    <div>
                      <strong>{b.label}</strong>
                      <small>{b.alert_asset ?? "No primary alert"}</small>
                    </div>
                    <span>{pretty(b.alert_rule ?? "Unknown rule")}</span>
                    <small>{b.environment}</small>
                    <button disabled={!!busy || !b.alert_asset} onClick={() => void run(b.bundle_handle)}>
                      {busy === b.bundle_handle ? "Starting…" : "Run bundle"}
                      <ArrowRight size={14} />
                    </button>
                  </div>
                ))}
              </>
            ) : (
              <>
                <div className="entry queue labels">
                  <span>Severity</span>
                  <span>Asset / failure class</span>
                  <span>Signals</span>
                  <span>First seen · UTC</span>
                  <span>Status</span>
                </div>
                {filtered.map((r) => (
                  <button className="entry queue" key={r.incident_id} onClick={() => open(r.incident_id)}>
                    <span className={"sev " + r.severity}>{r.severity || "—"}</span>
                    <div>
                      <strong>{r.asset || r.incident_id}</strong>
                      <small>
                        {r.environment} · {pretty(r.failure_class || r.stage || r.status)} ·{" "}
                        {r.incident_id.slice(-7)}
                      </small>
                    </div>
                    <span>{r.signal_count}</span>
                    <time>{time(r.first_observed)}</time>
                    <span className={r.review_status === "pending" ? "amber" : ""}>
                      {decisionName(r.review_status === "none" ? r.status : r.review_status)}
                    </span>
                    <ChevronRight size={15} />
                  </button>
                ))}
              </>
            )}
            {!(picker ? options : filtered).length && (
              <div className="blank">
                <ListFilter /> No matching {picker ? "bundles" : "incidents"}.{" "}
                <button onClick={() => select("All")}>Reset filters</button>
              </div>
            )}
          </section>
        </>
      )}
    </main>
  );
}
function Progress({ runId }: { runId: string }) {
  const [events, setEvents] = useState<TraceEvent[]>([]);
  useEffect(() => {
    let live = true,
      after = 0,
      timer: number;
    async function read() {
      try {
        const fresh = await call<TraceEvent[]>(`/runs/${runId}/events?after_seq=${after}`);
        if (live && fresh.length) {
          after = fresh[fresh.length - 1]!.seq;
          setEvents((prev) => [...prev, ...fresh].slice(-12));
        }
      } catch {
      }
      if (live) timer = window.setTimeout(read, 500);
    }
    void read();
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [runId]);
  const stage = events.at(-1)?.stage;
  return (
    <section className="panel pad" aria-live="polite">
      <h1>Investigating</h1>
      <div className="stages">
        {["observe", "investigate", "diagnose", "recommend", "prepare"].map((s) => (
          <span className={s === stage ? "current" : ""} key={s}>
            {s}
          </span>
        ))}
      </div>
      <StepList events={events} />
    </section>
  );
}
function Review({ pack, reload, canReview }: { pack: Pack; reload: () => void; canReview: boolean }) {
  const [action, setAction] = useState<"approve" | "reject" | "request_more" | null>(null);
  const [note, setNote] = useState(""),
    [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  const [key, setKey] = useState("");
  const r = pack.review;
  if (r.decision_state !== "awaiting_review")
    return (
      <div className="review saved">
        <Check size={16} />
        <strong>{pretty(r.decision_state)}</strong> {r.reviewer_reference} · {time(r.decided_at)} UTC · No
        change applied. {r.reason || r.question}
      </div>
    );
  if (!canReview) return <div className="review">Read only. A reviewer must record the decision.</div>;
  const approve =
    pack.recommendation.status === "proposed_not_applied" ? "Approve recommendation" : "Approve assessment";
  const labels = { approve, reject: "Reject", request_more: "Request more investigation" };
  async function confirm() {
    if (busy || !action) return;
    setBusy(true);
    try {
      await call(`/incidents/${pack.identity.incident_id}/packages/${pack.identity.revision}/review`, {
        method: "POST",
        body: JSON.stringify({
          fingerprint: pack.fingerprint,
          expected_revision: pack.identity.revision,
          idempotency_key: key,
          decision: action,
          ...(action === "request_more" ? { question: note.trim() } : { reason: note.trim() || undefined }),
        }),
      });
      reload();
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        reload();
        return;
      }
      const refused = e instanceof ApiError && e.status === 422 ? (e.body as { detail?: unknown } | null)?.detail : null;
      setError(
        typeof refused === "string"
          ? `Decision not saved: ${refused}.`
          : "Decision not saved. Check your session and retry.",
      );
      setBusy(false);
    }
  }
  return (
    <div className="review">
      <span>
        <ShieldCheck size={16} />
        Decision only. No change will be applied.
      </span>
      {(["request_more", "reject", "approve"] as const).map((a) => (
        <button
          key={a}
          className={a === "approve" ? "bright" : a === "reject" ? "reject" : ""}
          onClick={() => {
            setNote("");
            setAction(a);
            setKey(idempotencyKey());
            setError("");
          }}
        >
          {labels[a]}
        </button>
      ))}
      <Dialog.Root
        open={!!action}
        onOpenChange={(flag) => {
          if (!flag && !busy) setAction(null);
        }}
      >
        <Dialog.Portal>
          <Dialog.Overlay className="veil" />
          <Dialog.Content className="modal">
            <Dialog.Title>{action && labels[action]}</Dialog.Title>
            <Dialog.Description>
              Revision {pack.identity.revision} · {pack.observation.locations.alerting_asset}. This decision
              records your review only. No change will be applied.
            </Dialog.Description>
            <p>{pack.recommendation.withheld_reason || pack.recommendation.description}</p>
            <label>
              {action === "request_more"
                ? "What should be investigated?"
                : action === "reject"
                  ? "Reason for rejection"
                  : "Note (optional)"}
              <textarea rows={3} value={note} maxLength={500} onChange={(e) => setNote(e.target.value)} />
            </label>
            {error && <p role="alert">{error}</p>}
            <div className="actions">
              <Dialog.Close disabled={busy}>Cancel</Dialog.Close>
              <button
                className="bright"
                disabled={busy || (action !== "approve" && !note.trim())}
                onClick={() => void confirm()}
              >
                {busy ? "Recording…" : "Confirm decision"}
              </button>
            </div>
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>
    </div>
  );
}
function Decision({ pack: p, canReview, reload }: { pack: Pack; canReview: boolean; reload: () => void }) {
  const [tab, setTab] = useState<(typeof tabs)[number]>("Findings");
  const choose = (next: (typeof tabs)[number]) => {
    setTab(next);
    window.requestAnimationFrame(() => {
      document.querySelector(".desk .tabs")?.scrollIntoView({ block: "start" });
    });
  };
  const [opened, show] = useState("");
  const {
    identity: id,
    observation: o,
    investigation: i,
    diagnosis: d,
    recommendation: r,
    run_declaration: u,
  } = p;
  const base = `/api/v1/incidents/${id.incident_id}/packages/${id.revision}`;
  const run = `/api/v1/runs/${id.run_id}`;
  const cites = (ids: string[]) => (
    <span className="refs">
      {[...new Set(ids)].map((key) => (
        <button key={key} aria-label={"Evidence " + key} onClick={() => show(key)}>
          {key}
        </button>
      ))}
    </span>
  );
  const record = p.evidence.records.find((e) => e.evidence_id === opened);
  const derived = p.evidence.derivations.find((e) => e.derivation_id === opened);
  const claim = p.diagnosis.claims.find((c) => c.claim_id === opened);
  const hypothesis = p.investigation.hypotheses.find((h) => h.hypothesis_id === opened);
  const kind = record
    ? "Evidence"
    : derived
      ? "Calculation"
      : claim
        ? "Claim"
        : hypothesis
          ? "Hypothesis"
          : "Reference";
  const proposed = r.status === "proposed_not_applied";
  const target =
    typeof r.target === "string"
      ? r.target
      : Object.entries(r.target)
          .map(([k, v]) => (k === "file" ? v : k + " " + v))
          .join(" · ");
  const count = (status: string) => i.impact.filter((a) => a.status === status).length;
  const coverage = i.coverage_gaps.length;
  const flags = p.evidence.records.filter((e) => e.flags.length);
  const past = i.history_hints ?? [];
  return (
    <>
      <div className="heading">
        <div>
          <div className="kicker">
            {id.environment === "unknown" ? "environment not stated" : id.environment} / {pretty(d.failure_class)}
          </div>
          <h1>{o.locations.alerting_asset || o.trigger || "Unresolved signal"}</h1>
        </div>
        <div className="actions">
          <a href={base} download={id.incident_id + ".json"}>
            <FileJson size={15} />
            JSON
          </a>
          <a href={base + "/report.html"} target="_blank" rel="noreferrer">
            <FileText size={15} />
            Report
            <ArrowUpRight size={13} />
          </a>
        </div>
      </div>
      <div className="ribbon">
        <span className={"sev " + o.severity.level}>{o.severity.level}</span>
        <span>{pretty(o.verdict)}</span>
        <span>{d.cause_grade} confidence</span>
        <span title={id.input_source?.digest ? "sha256 " + id.input_source.digest : undefined}>
          {id.input_source?.mode === "live_collection"
            ? `Collected live · ${id.input_source.files} files · ${time(id.input_source.collected_at)} UTC`
            : id.input_source?.mode === "none"
              ? "No evidence opened"
              : "Recorded bundle"}
        </span>
        <button onClick={() => choose("Impact")}>
          {count("confirmed_affected")} affected · {count("at_risk")} at risk
        </button>
        {id.degraded && (
          <button
            className={u.model_name === "disabled" ? undefined : "amber"}
            onClick={() => choose("Run")}
          >
            {u.model_name === "disabled" ? "Rules only · Details" : "Degraded run · Details"}
          </button>
        )}
        {coverage > 0 && <button onClick={() => choose("Run")}>{coverage} coverage {coverage === 1 ? "gap" : "gaps"}</button>}
        {flags.length > 0 && (
          <button className="amber" onClick={() => choose("Evidence")}>
            {flags.length} flagged
          </button>
        )}
      </div>
      {id.follow_up_question && (
        <p>
          Follow-up of revision {id.parent_revision}: {id.follow_up_question}
        </p>
      )}
      {id.follow_up_answer && <p>{id.follow_up_answer}</p>}
      {id.what_changed && (
        <div className="warn">
          {Object.keys(id.what_changed).length
            ? Object.entries(id.what_changed).map(([k, v]) => (
                <p key={k}>
                  {pretty(k)} · {v.join(LISTED.test(k) ? "; " : " → ")}
                </p>
              ))
            : "Rechecked the same evidence. Diagnosis and advice are unchanged."}
        </div>
      )}
      <section className="overview panel" aria-label="Summary of the incident">
        <div className="wide">
          <h2>What broke</h2>
          <p className="fact">
            <strong>{o.locations.first_failing_component || "Unconfirmed component"}</strong>
            {o.locations.first_failing_time && ` failed first, at ${time(o.locations.first_failing_time)} UTC. `}
            {!o.locations.first_failing_time && ". "}
            {sentence(o.verdict_reason.replace(/ \([DE]\d+\)$/, ""))}.{" "}
            {cites(o.lateness.derivation_id ? [o.lateness.derivation_id] : o.trigger_evidence_ids)}
          </p>
        </div>
        <div className="why">
          <h2>Root cause</h2>
          <p className="lead">{d.root_cause_statement}</p>
          <p>{cites(behindCause(d).slice(0, 8))}</p>
        </div>
        <div className="change">
          <h2>
            {proposed ? "Proposed change" : r.withheld_reason ? "Change withheld" : "Assessment"}{" "}
            <span className="tag">Not applied</span>
          </h2>
          <p className="lead">{r.description || r.phase_note}</p>
          {r.proposed_change ? <Diff change={r.proposed_change} /> : target !== "unknown" && <code>{target}</code>}
          <p>{r.withheld_reason || r.prerequisites[0] || r.risks[0]}</p>
          <button className="quiet" onClick={() => choose("Proposal")}>
            Review risks and checks <ArrowRight size={14} />
          </button>
        </div>
        <div className="sure">
          <h2>How sure is this?</h2>
          <p className="fact">
            <strong>{d.cause_grade} confidence.</strong> {sentence(d.grade_reasons.slice(0, 4).join("; "))}.
          </p>
          {(d.missing_checks[0] ?? d.open_questions[0]) && (
            <p>
              <strong>Still open:</strong> {d.missing_checks[0] ?? d.open_questions[0]}
            </p>
          )}
          {past.length > 0 && (
            <p>
              <strong>Similar past incident:</strong> {past[0]?.incident_id}, {past[0]?.summary}{" "}
              {past[0]?.evidence_id && cites([past[0].evidence_id])}
            </p>
          )}
        </div>
      </section>
      <Review key={p.fingerprint} pack={p} canReview={canReview} reload={reload} />
      <nav className="tabs" aria-label="Investigation sections">
        {tabs.map((t) => (
          <button key={t} aria-pressed={tab === t} onClick={() => choose(t)}>
            {t}
          </button>
        ))}
      </nav>
      <section className="panel pad detail">
        {tab === "Findings" && (
          <>
            {(d.narrative ?? []).length > 0 && (
              <>
                <h2>Summary</h2>
                {(d.narrative ?? []).map((line, n) => (
                  <p key={n}>
                    {line.text} {cites(line.cites)}
                  </p>
                ))}
              </>
            )}
            <h2>Evidence chain</h2>
            {!d.causal_links.length && <p>No causal link established.</p>}
            {d.causal_links.map((l) => (
              <div className="chain" key={l.claim_id}>
                <span className="num">{l.order}</span>
                <div>
                  <strong>{l.statement}</strong> {cites(l.supporting_ids)}
                  <details>
                    <summary>{pretty(l.status)} · What could change this?</summary>
                    <p>
                      {l.reversing_evidence} {cites(l.counterevidence_ids)}
                    </p>
                  </details>
                </div>
              </div>
            ))}
            <h3>Confidence and uncertainty</h3>
            <Lines items={[...d.grade_reasons, ...(p.knowledge ? [] : d.missing_checks), ...d.open_questions]} />
            {past.length > 0 && (
              <>
                <h3>Similar past incidents</h3>
                {past.map((h) => (
                  <p key={h.incident_id}>
                    <strong>{h.incident_id}</strong> · {h.summary} · {h.similarity.join("; ")}{" "}
                    {h.evidence_id && cites([h.evidence_id])}
                  </p>
                ))}
                <p>Past incidents guide the search. They are never evidence for this cause.</p>
              </>
            )}
            {p.knowledge && <Known knowledge={p.knowledge} cites={cites} />}
            <Severity severity={o.severity} cites={cites} />
            <h3>Signal grouping</h3>
            {o.alerts.map((a, n) => (
              <p key={n}>
                {pretty(a.rule)} · {a.grouping_reason} {cites(a.evidence_ids)}
              </p>
            ))}
          </>
        )}
        {tab === "Proposal" && (
          <>
            <h2>
              {pretty(r.status)} {r.advice_grade && <small>Advice confidence · {r.advice_grade}</small>}
            </h2>
            {r.withheld_reason && <p className="warn">{r.withheld_reason}</p>}
            <p>
              {r.description} {cites(r.evidence_ids)}
            </p>
            {r.owner && <p>Owner · {r.owner}</p>}
            {r.proposed_change ? (
              <>
                <Diff change={r.proposed_change} />
                <p>
                  Basis · {r.proposed_change.basis} {cites(r.proposed_change.evidence_ids)}
                </p>
              </>
            ) : (
              proposed && r.before_after && <pre>{r.before_after}</pre>
            )}
            {(r.affected_components ?? []).length > 0 && (
              <>
                <h3>Affected components</h3>
                {(r.affected_components ?? []).map((c) => (
                  <p key={c.name}>
                    <strong>{c.name}</strong> · {c.effect} {cites(c.evidence_ids)}
                  </p>
                ))}
              </>
            )}
            {r.prerequisites.length + r.assumptions.length > 0 && (
              <>
                <h3>Prerequisites and assumptions</h3>
                <Lines items={[...r.prerequisites, ...r.assumptions]} />
              </>
            )}
            <h3>Risks</h3>
            {r.risks.length ? <Lines items={r.risks} /> : "No risk assessment supplied."}
            <h3>Validation plan · not executed</h3>
            <Lines items={r.validation} />
            {(r.stop_conditions ?? []).length > 0 && (
              <>
                <h3>Stop conditions</h3>
                <Lines items={r.stop_conditions ?? []} />
              </>
            )}
            <h3>Rollback</h3>
            {r.rollback || "No change proposed."}
          </>
        )}
        {tab === "Timeline" && (
          <>
            <h2>Events · UTC</h2>
            {i.timeline.length === 0 && <p>No verified timeline.</p>}
            {i.timeline.map((t, n) => (
              <div className="line" key={n}>
                <time>{time(t.time)}</time>
                <span>{pretty(t.kind)}</span>
                <div>
                  {t.label} {cites(t.evidence_ids)}
                </div>
              </div>
            ))}
            {i.observed_differences.length > 0 && <h3>Last success → first failure</h3>}
            {i.observed_differences.map((x) => (
              <p key={x.attribute}>
                {pretty(x.attribute)} · {String(x.healthy)} → {String(x.failing)}
              </p>
            ))}
          </>
        )}
        {tab === "Impact" && (
          <>
            <Travelled steps={i.dependencies?.propagation ?? []} cites={cites} />
            <h3>Reports and extracts at risk</h3>
            {!i.impact.length && <p>Impact remains unverified.</p>}
            {i.impact.map((a) => (
              <div className="line" key={a.asset}>
                <strong>{a.asset}</strong>
                <span>{pretty(a.status)}</span>
                <div>
                  {a.reason} {cites(a.evidence_ids)}
                </div>
              </div>
            ))}
            {i.dependencies && <Neighbours dependencies={i.dependencies} cites={cites} />}
            <h3>Recorded links</h3>
            {i.edges.map((edge, n) => (
              <p key={n}>
                {edge.from_handle} → {edge.to_handle} · {edge.verification} {cites(edge.evidence_ids)}
              </p>
            ))}
          </>
        )}
        {tab === "Steps" && <Steps runId={id.run_id} />}
        {tab === "Hypotheses" && (
          <>
            <h2>Competing explanations</h2>
            {!i.hypotheses.length && <p>No hypotheses were opened.</p>}
            {ranked(i.hypotheses).map((h) => (
              <details key={h.hypothesis_id}>
                <summary>
                  <span className="tag">{h.status}</span> {h.description || pretty(h.mechanism)}
                </summary>
                <p>{h.closure_reason || "Unresolved"}</p>
                <p>
                  For {cites(h.evidence_for)} Against {cites(h.evidence_against)}
                </p>
              </details>
            ))}
          </>
        )}
        {tab === "Evidence" && (
          <>
            <h2>Source records and calculations</h2>
            {p.evidence.records.map((e) => (
              <button className="record" key={e.evidence_id} onClick={() => show(e.evidence_id)}>
                <code>{e.evidence_id}</code>
                <strong>
                  {pretty(e.source_type)} {e.flags.length > 0 && "· Flagged"}
                </strong>
                <span>{e.capability}</span>
                <time>{time(e.event_time)}</time>
              </button>
            ))}
            {p.evidence.derivations.map((e) => (
              <button className="record" key={e.derivation_id} onClick={() => show(e.derivation_id)}>
                <code>{e.derivation_id}</code>
                {pretty(e.kind)}
              </button>
            ))}
          </>
        )}
        {tab === "Run" && (
          <>
            <h2>Run declaration</h2>
            <p>
              {u.model_name} · {u.model_calls} model calls attempted, {u.model_calls_completed ?? 0} completed,{" "}
              {u.model_calls_failed ?? 0} failed · {u.tokens.input} in / {u.tokens.output} out ·{" "}
              {Object.values(u.source_calls).reduce((a, b) => a + b, 0)} source calls · {u.elapsed_s}s
              {u.resources?.worker_cpu_seconds !== undefined &&
                ` · ${u.resources.worker_cpu_seconds}s of processor time, ${u.resources.worker_peak_memory_mb} MB of memory`}
            </p>
            <p>Evidence cutoff · {time(id.data_cutoff)} UTC</p>
            <Lines items={id.degraded_reasons} />
            <div className="actions">
              <a href={run + "/trace"} target="_blank" rel="noreferrer">
                Trace ↗
              </a>
              <a href={run + "/usage"} target="_blank" rel="noreferrer">
                Usage ↗
              </a>
              <a href={base + "/report.md"} download>
                Markdown
              </a>
            </div>
            {p.ai_contribution && (
              <>
                <h3>AI contribution</h3>
                <p>
                  {p.ai_contribution.statement} Reasoning: {pretty(p.identity.reasoning ?? "rules_only")}.
                </p>
                <table className="ai-roles">
                  <thead>
                    <tr>
                      <th scope="col">Role</th>
                      <th scope="col">Status</th>
                      <th scope="col">What it did</th>
                      <th scope="col">Effect</th>
                    </tr>
                  </thead>
                  <tbody>
                    {p.ai_contribution.roles.map((r) => (
                      <tr key={r.role}>
                        <td>{pretty(r.role)}</td>
                        <td>{pretty(r.status)}</td>
                        <td>{r.summary}</td>
                        <td>
                          {r.decision?.effect ?? ""}
                          {r.decision?.result_ids.length ? ` (${r.decision.result_ids.join(", ")})` : ""}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </>
            )}
            <h3>Coverage and stop reason</h3>
            {i.stop_reason}
            <Lines items={[...i.coverage_gaps, ...i.skipped_checks, ...(i.coverage_notes ?? [])]} />
            {i.loops.map((l, n) => (
              <p key={n}>
                {l.unresolved_question} · {l.read_requested} · {l.result}
              </p>
            ))}
          </>
        )}
      </section>
      <Dialog.Root
        open={!!opened}
        onOpenChange={(v) => {
          if (!v) show("");
        }}
      >
        <Dialog.Portal>
          <Dialog.Overlay className="veil" />
          <Dialog.Content className="modal drawer">
            <Dialog.Close className="close" aria-label="Close evidence">
              <X size={16} />
            </Dialog.Close>
            <Dialog.Title>
              {kind} {opened}
            </Dialog.Title>
            <Dialog.Description>
              {record?.capability ||
                derived?.kind ||
                (claim && `${claim.status} · ${claim.origin === "model" ? "model" : "rules"}`) ||
                (hypothesis && `${hypothesis.mechanism} · ${hypothesis.status}`) ||
                "Not in this package"}
            </Dialog.Description>
            {record && (
              <>
                <h3>Source</h3>
                <code>{JSON.stringify(record.locator)}</code>
                <p>
                  {record.origin_key} · {record.revision || "No revision"}
                </p>
                <p>{time(record.event_time)} UTC</p>
                {record.flags.length > 0 && (
                  <p className="warn">Flagged · {[...new Set(record.flags.map((f) => pretty(String(f.kind))))].join(", ")}</p>
                )}
                <h3>Sanitized record</h3>
                <pre>{record.excerpt || record.excerpt_omitted_reason || "Excerpt withheld"}</pre>
              </>
            )}
            {derived && (
              <>
                <p>{derived.method}</p>Inputs {cites(derived.inputs)}
                <pre>{JSON.stringify(derived.result, null, 2)}</pre>
              </>
            )}
            {claim && (
              <>
                <p>{claim.statement}</p>
                <h3>Supported by</h3>
                {cites(claim.supporting_ids)}
                {!!claim.conflicting_ids?.length && (
                  <>
                    <h3>Conflicting</h3>
                    {cites(claim.conflicting_ids)}
                  </>
                )}
              </>
            )}
            {hypothesis && (
              <>
                <p>{hypothesis.description}</p>
                {hypothesis.closure_reason && <p>{hypothesis.closure_reason}</p>}
                <h3>For</h3>
                {hypothesis.evidence_for.length ? cites(hypothesis.evidence_for) : <p>None</p>}
                <h3>Against</h3>
                {hypothesis.evidence_against.length ? cites(hypothesis.evidence_against) : <p>None</p>}
              </>
            )}
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>
    </>
  );
}

function IncidentView({ incidentId, reviewer }: { incidentId: string; reviewer: boolean }) {
  const [detail, setDetail] = useState<IncidentDetail | null>(null),
    [pack, setPack] = useState<Pack | null>(null);
  const [revision, setRevision] = useState<number | null>(null),
    [version, refresh] = useState(0),
    [error, setError] = useState(false);
  useEffect(() => {
    let live = true,
      timer: number,
      last = "";
    async function load() {
      try {
        const d = await call<IncidentDetail>("/incidents/" + incidentId);
        const rev = revision ?? d.current_revision;
        const key = [rev, d.status, d.review_status].join("/");
        if (key !== last) {
          const next =
            rev && (revision || !isActive(d.status))
              ? await call<Pack>(`/incidents/${incidentId}/packages/${rev}`)
              : null;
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
      if (live) timer = window.setTimeout(load, 2000);
    }
    void load();
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [incidentId, revision, version]);
  const reload = () => {
    setPack(null);
    setDetail(null);
    setRevision(null);
    refresh((x) => x + 1);
  };
  return (
    <main className="desk">
      <div className="crumb">
        <a href="#/">
          <ArrowLeft size={14} /> Incidents
        </a>
        <code>{incidentId}</code>
        {detail?.revisions.length ? (
          <select
            aria-label="Package revision"
            value={revision ?? ""}
            onChange={(e) => {
              setPack(null);
              setRevision(Number(e.target.value) || null);
            }}
          >
            <option value="">Latest · r{detail.current_revision}</option>
            {detail.revisions
              .filter((x) => x !== detail.current_revision)
              .map((x) => (
                <option key={x} value={x}>
                  Revision {x}
                </option>
              ))}
          </select>
        ) : null}
      </div>
      {error && (
        <p role="alert" className="warn">
          Cannot refresh this incident. Retrying…
        </p>
      )}
      {!detail && !error && <Spinner label="Loading incident" />}
      {!revision && detail && isActive(detail.status) && detail.active_run_id && (
        <Progress runId={detail.active_run_id} />
      )}
      {detail?.status === "failed" && (
        <p className="warn">
          Investigation failed.{" "}
          {detail.active_run_id && <a href={`/api/v1/runs/${detail.active_run_id}/trace`}>Inspect trace</a>}
        </p>
      )}
      {pack && (
        <Decision
          key={pack.identity.revision}
          pack={pack}
          reload={reload}
          canReview={reviewer && !error && !revision && detail?.status === "awaiting_review"}
        />
      )}
    </main>
  );
}
export function App() {
  const [status, setStatus] = useState<SetupStatus | null>(null);
  const [session, setSession] = useState<Session | null>(null);
  const [booted, setBooted] = useState(false);
  const [expired, setExpired] = useState(false);
  const [route, navigate] = useHashRoute();
  useEffect(() => {
    const listener = () => {
      setSession((current) => {
        if (current) setExpired(true);
        return null;
      });
    };
    window.addEventListener(EXPIRED_EVENT, listener);
    return () => window.removeEventListener(EXPIRED_EVENT, listener);
  }, []);
  useEffect(() => {
    void Promise.all([
      modelsApi.setupStatus().catch(() => null),
      call<Session>("/auth/me").catch(() => null),
    ]).then(([setup, me]) => {
      if (me) setCsrf(me.csrf_token);
      setStatus(setup);
      setSession(me);
      setBooted(true);
    });
  }, []);
  const signOut = () => {
    void call("/auth/logout", { method: "POST" }).finally(() => {
      setSession(null);
      setExpired(false);
      navigate("/");
    });
  };
  const finishSetup = (incidentId: string | null) => {
    setStatus((current) => (current ? { ...current, needs_setup: false } : current));
    navigate(incidentId ? "/incidents/" + incidentId : "/");
  };
  if (!booted)
    return (
      <div className="boot">
        <Spinner label="Loading Tracer" />
      </div>
    );
  const wizard = status?.needs_setup && !status.eval_locked && (!session || session.role === "admin");
  if (wizard)
    return (
      <Wizard session={session} offline={status.offline} onSession={setSession} onFinished={finishSetup} />
    );
  if (!session)
    return (
      <Login
        notice={expired ? "You were signed out after a period without activity. Sign in again to continue." : undefined}
        onDone={(next) => {
          setExpired(false);
          setSession(next);
        }}
      />
    );
  const openIncident = (id: string) => {
    navigate("/incidents/" + id);
  };
  const incident = /^\/incidents\/([\w-]+)$/.exec(route)?.[1];
  return (
    <>
      <Header session={session} route={route} onSignOut={signOut} />
      <DefaultPasswordBanner session={session} />
      {route === "/account" ? (
        <Account session={session} onSession={setSession} />
      ) : route === "/models" ? (
        session.role === "admin" ? (
          <ModelsPage onOpenIncident={openIncident} />
        ) : (
          <ReadOnlyModel />
        )
      ) : incident ? (
        <IncidentView key={incident} incidentId={incident} reviewer={session.role === "reviewer"} />
      ) : (
        <Inbox session={session} open={openIncident} />
      )}
    </>
  );
}
