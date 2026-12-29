import * as Menu from "@radix-ui/react-dropdown-menu";
import * as Popover from "@radix-ui/react-popover";
import { ChevronDown, ClipboardCopy, FileCode, FileJson, FileText, Info, Share2 } from "lucide-react";
import { useEffect, useRef, useState, type MouseEvent } from "react";
import type { Pack } from "../api";
import { reach } from "../inbox/start";
import { GROUPS, sectionLabel, sectionPath, type Section } from "../shell/routes";
import { sourceSummary } from "../sources";
import { briefFor } from "./brief";
import { Cites, Records } from "./cites";
import { DecisionBar, Recorded } from "./DecisionBar";
import { EvidenceList } from "./EvidenceList";
import { handover } from "./handover";
import { Hypotheses, ImpactView, TimelineView } from "./Sections";
import { Inspector } from "./Inspector";
import { delayOf, MODES, modeOf, verdictName } from "./labels";
import { Overview } from "./Overview";
import { Proposal } from "./Proposal";
import { asSentence, moment, pretty, readable } from "./text";
import { Workspace } from "./code/Workspace";
import { Usage } from "./Usage";
import { Steps } from "./Views";

const LISTED = /^(evidence|gaps|questions)_/;

function Share({ base, name, text }: { base: string; name: string; text: () => string }) {
  const [said, say] = useState("");
  useEffect(() => {
    if (!said) return;
    const timer = window.setTimeout(() => say(""), 2500);
    return () => window.clearTimeout(timer);
  }, [said]);
  const copy = () => {
    const done = navigator.clipboard?.writeText(text()) ?? Promise.reject(new Error("no clipboard"));
    done.then(
      () => say("Handover copied"),
      () => say("Copy not allowed here"),
    );
  };
  return (
    <>
      <span className="copied" role="status">{said}</span>
      <Menu.Root>
        <Menu.Trigger className="btn">
          <Share2 size={15} aria-hidden="true" />
          Share
          <ChevronDown size={14} aria-hidden="true" />
        </Menu.Trigger>
        <Menu.Portal>
          <Menu.Content className="menu" align="end" sideOffset={6}>
            <Menu.Item onSelect={copy}>
              <ClipboardCopy size={15} aria-hidden="true" />
              Copy handover
            </Menu.Item>
            <Menu.Item asChild>
              <a href={base + "/report.html"} target="_blank" rel="noreferrer">
                <FileText size={15} aria-hidden="true" />
                Report
              </a>
            </Menu.Item>
            <Menu.Item asChild>
              <a href={base + "/report.md"} download>
                <FileCode size={15} aria-hidden="true" />
                Markdown
              </a>
            </Menu.Item>
            <Menu.Item asChild>
              <a href={base} download={name}>
                <FileJson size={15} aria-hidden="true" />
                JSON
              </a>
            </Menu.Item>
          </Menu.Content>
        </Menu.Portal>
      </Menu.Root>
    </>
  );
}

function Grade({ grade, none }: { grade: string | null; none: string }) {
  const steps = ["Low", "Medium", "High"].indexOf(grade ?? "") + 1;
  return (
    <dd className="grade">
      {steps > 0 && (
        <span className="bars" aria-hidden="true">
          {[1, 2, 3].map((n) => (
            <i key={n} className={n <= steps ? "on" : undefined} />
          ))}
        </span>
      )}
      {grade ?? none}
    </dd>
  );
}

function origin(source: Pack["identity"]["input_source"]): string {
  if (source?.mode === "live_collection")
    return ["Collected live", source.sources?.length ? sourceSummary(source.sources) : "", `${moment(source.collected_at)} UTC`].filter(Boolean).join(" · ");
  return source?.mode === "none" ? "No evidence opened" : "Recorded case";
}

export function Decision({ pack: p, section, canReview, canEdit, reload }: { pack: Pack; section: Section; canReview: boolean; canEdit: boolean; reload: (notice?: string) => void }) {
  const [opened, open] = useState("");
  const bar = useRef<HTMLElement>(null);
  const { identity: id, observation: o, investigation: i, diagnosis: d } = p;
  const base = `/api/v1/incidents/${id.incident_id}/packages/${id.revision}`;
  const run = `/api/v1/runs/${id.run_id}`;
  const show = (key: string) => {
    if (key) reach("evidence");
    open(key);
  };
  const cites = (ids: string[]) => <Cites ids={ids} show={show} />;
  const records = (ids: string[]) => <Records ids={ids} show={show} />;
  const go = (next: Section) => {
    window.location.replace(sectionPath(id.incident_id, next));
    window.requestAnimationFrame(() => {
      const top = bar.current?.getBoundingClientRect().top ?? 0;
      if (top < 0 || next !== "overview") bar.current?.scrollIntoView({ block: "start" });
    });
  };
  const follow = (next: Section) => (event: MouseEvent) => {
    if (event.metaKey || event.ctrlKey || event.shiftKey) return;
    event.preventDefault();
    go(next);
  };
  const brief = briefFor(p);
  const count = (status: string) => i.impact.filter((a) => a.status === status).length;
  const flagged = p.evidence.records.filter((e) => e.flags.length).length;
  const gaps = i.coverage_gaps.length;
  const mode = modeOf(p);
  const failed = o.locations.first_failing_component && o.locations.first_failing_time;
  const about: [string, string][] = [
    ["Kind of failure", asSentence(pretty(d.failure_class)).replace(/\.$/, "")],
    ["Verdict", asSentence(o.verdict_reason)],
    ["Environment", id.environment === "unknown" ? "Not stated" : id.environment],
    ...(failed ? [["First failure", `${moment(o.locations.first_failing_time)} UTC`] as [string, string]] : []),
    ["Source", origin(id.input_source)],
    ["Revision", String(id.revision)],
    ["Incident", id.incident_id],
  ];
  const group = GROUPS.find((g) => g.sections.includes(section)) ?? GROUPS[0]!;
  const notes: [string, "amber" | undefined, Section][] = [];
  if (mode !== "model") notes.push([MODES[mode].label, mode === "fallback" ? "amber" : undefined, "usage"]);
  if (id.degraded && mode === "model") notes.push(["Part of the run was not available", "amber", "usage"]);
  if (gaps > 0) notes.push([`${gaps} coverage ${gaps === 1 ? "gap" : "gaps"}`, undefined, "usage"]);
  if (flagged > 0) notes.push([`${flagged} flagged ${flagged === 1 ? "record" : "records"}`, "amber", "evidence"]);
  return (
    <>
      <div className="page-head incident-head">
        <div>
          <h1>
            <span>{brief.component}</span>
          </h1>
          <div className="marks">
            <span className={`sev ${o.severity.level}`}>
              <span className="unseen">Severity </span>
              {o.severity.level}
            </span>
            <span className="tag">{verdictName(o.verdict)}</span>
            {notes.map(([text, tone, to]) => (
              <button key={text} className={`tag ${tone ?? ""}`} onClick={() => go(to)}>
                {text}
              </button>
            ))}
          </div>
          <p>
            {readable(brief.consequence.text)} {records(brief.consequence.evidence_ids)}
          </p>
        </div>
        <div className="actions">
          <Popover.Root>
            <Popover.Trigger className="btn">
              <Info size={15} aria-hidden="true" />
              Details
            </Popover.Trigger>
            <Popover.Portal>
              <Popover.Content className="popover" align="end" sideOffset={6} aria-label="Incident details">
                <dl className="sheet">
                  {about.map(([name, value]) => (
                    <div key={name}>
                      <dt>{name}</dt>
                      <dd>{value}</dd>
                    </div>
                  ))}
                </dl>
              </Popover.Content>
            </Popover.Portal>
          </Popover.Root>
          <Share base={base} name={id.incident_id + ".json"} text={() => handover(p, brief, window.location.href)} />
        </div>
      </div>
      <Recorded review={p.review} />
      <dl className="key" aria-label="Key facts">
        <div>
          <dt>Delay</dt>
          <dd>{delayOf(o)}</dd>
        </div>
        <div>
          <dt>Impact</dt>
          <dd>
            {count("confirmed_affected")} affected, {count("at_risk")} at risk
          </dd>
        </div>
        <div>
          <dt>Cause confidence</dt>
          <Grade grade={brief.cause_confidence} none="Not assessed" />
        </div>
        <div>
          <dt>Advice confidence</dt>
          <Grade grade={brief.advice_confidence} none={brief.proposed ? "Not assessed" : "Nothing proposed"} />
        </div>
      </dl>
      {(id.follow_up_question || id.what_changed) && (
        <div className="callout plain follow">
          {id.follow_up_question && (
            <p>
              Follow-up of revision {id.parent_revision}: {id.follow_up_question}
            </p>
          )}
          {id.follow_up_answer && <p>{id.follow_up_answer}</p>}
          {id.follow_up_basis && <p className="faint">{readable(id.follow_up_basis)}</p>}
          {id.what_changed &&
            (Object.keys(id.what_changed).length ? (
              Object.entries(id.what_changed).map(([k, v]) => (
                <p key={k}>
                  <strong>{asSentence(pretty(k)).replace(/\.$/, "")}</strong> {v.join(LISTED.test(k) ? "; " : " → ")}
                </p>
              ))
            ) : (
              <p>Rechecked the same evidence. Diagnosis and advice are unchanged.</p>
            ))}
        </div>
      )}
      <nav className="sections" aria-label="Investigation sections" ref={bar}>
        {GROUPS.map((g) => (
          <a key={g.label} href={sectionPath(id.incident_id, g.sections[0]!)} aria-current={g === group ? "page" : undefined} onClick={follow(g.sections[0]!)}>
            {g.label}
          </a>
        ))}
      </nav>
      <div className="detail">
        {group.sections.length > 1 && (
          <nav className="segment views" aria-label={`${group.label} views`}>
            {group.sections.map((s) => (
              <a key={s} href={sectionPath(id.incident_id, s)} aria-current={s === section ? "page" : undefined} onClick={follow(s)}>
                {sectionLabel(s)}
              </a>
            ))}
          </nav>
        )}
        {section === "overview" && <Overview pack={p} brief={brief} cites={cites} records={records} show={show} recordOpen={!!opened} go={go} />}
        {section === "code" && <Workspace pack={p} canEdit={canEdit} cites={cites} show={show} />}
        {section === "checks" && <Proposal pack={p} cites={cites} go={go} />}
        {section === "impact" && <ImpactView pack={p} cites={cites} />}
        {section === "timeline" && <TimelineView investigation={i} cites={cites} />}
        {section === "hypotheses" && <Hypotheses hypotheses={i.hypotheses} cites={cites} />}
        {section === "evidence" && <EvidenceList evidence={p.evidence} show={show} />}
        {section === "usage" && (
          <>
            <Usage pack={p} base={base} run={run} cites={cites} />
            <Steps runId={id.run_id} />
          </>
        )}
      </div>
      <DecisionBar key={p.fingerprint} pack={p} canReview={canReview} reload={reload} />
      <Inspector pack={p} opened={opened} show={show} />
    </>
  );
}
