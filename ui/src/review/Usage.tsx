import { ArrowUpRight } from "lucide-react";
import type { Attempt, Pack } from "../api";
import type { CitesFor } from "./cites";
import { choiceOf, MODES, modeOf, purposeName } from "./labels";
import { Block, Line, Points } from "./parts";
import { asSentence, asTitle, moment } from "./text";

const TONES: Record<string, string> = { used: "good", rejected: "warn", unavailable: "warn", timed_out: "warn" };

function Asked({ attempt: a, cites }: { attempt: Attempt; cites: CitesFor }) {
  return (
    <article className="asked">
      <header>
        <h3>{purposeName(a.purpose)}</h3>
        <span className={`tag ${TONES[a.status] ?? ""}`}>{asTitle(a.status)}</span>
      </header>
      {a.trigger && (
        <p>
          Asked because {a.trigger} {cites(a.trigger_evidence)}
        </p>
      )}
      <dl className="compare">
        {a.default_choice && (
          <>
            <div>
              <dt>Rules would choose</dt>
              <dd>{a.default_choice}</dd>
            </div>
            <div>
              <dt>Model chose</dt>
              <dd>
                {choiceOf(a)} {cites(a.cited_evidence ?? [])}
              </dd>
            </div>
          </>
        )}
        {a.returned_evidence?.length > 0 && (
          <div>
            <dt>Record returned</dt>
            <dd>{cites(a.returned_evidence)}</dd>
          </div>
        )}
        <div>
          <dt>What changed</dt>
          <dd>{a.consequence === "none" ? "Nothing" : asSentence(a.consequence)}</dd>
        </div>
        {a.verdict && (
          <div>
            <dt>Rule check</dt>
            <dd>{asSentence(a.verdict)}</dd>
          </div>
        )}
        {a.rejected?.length > 0 && (
          <div>
            <dt>Rejected output</dt>
            <dd>{a.rejected.map(asSentence).join(" ")}</dd>
          </div>
        )}
        {a.fallback_reason && (
          <div>
            <dt>Fell back because</dt>
            <dd>{asSentence(a.fallback_reason)}</dd>
          </div>
        )}
      </dl>
      {a.calls > 0 && (
        <small>
          {a.latency_s !== null && a.latency_s !== undefined && `${a.latency_s} s · `}
          {a.input_tokens ?? 0} tokens in, {a.output_tokens ?? 0} out
        </small>
      )}
    </article>
  );
}

export function Usage({ pack: p, base, run, cites }: { pack: Pack; base: string; run: string; cites: CitesFor }) {
  const { run_declaration: u, investigation: i, identity: id } = p;
  const mode = MODES[modeOf(p)];
  const roles = p.ai_contribution?.roles ?? [];
  const attempts = roles.flatMap((r) => r.decision?.attempts ?? []);
  const silent = roles.filter((r) => !r.decision?.attempts?.length);
  const suggested = roles.flatMap((r) => r.decision?.suggestions ?? []);
  const narrative = p.diagnosis.narrative ?? [];
  const live = id.input_source?.mode === "live_collection";
  const total = Object.values(u.source_calls).reduce((a, b) => a + b, 0);
  const facts: [string, string][] = [
    ["Reasoning", mode.label],
    ["Evidence", live ? "Collected live" : "Recorded case"],
    ["Model", u.model_name === "disabled" ? "None" : u.model_name],
    ["Model calls", u.model_calls ? `${u.model_calls_completed ?? 0} of ${u.model_calls} completed` : "0"],
    ["Tokens", `${u.tokens.input ?? 0} in, ${u.tokens.output ?? 0} out`],
    ["Source reads", String(total)],
    ["Run time", `${u.elapsed_s} s`],
    ...(u.resources?.worker_cpu_seconds !== undefined
      ? ([["Processor and memory", `${u.resources.worker_cpu_seconds} s, ${u.resources.worker_peak_memory_mb} MB`]] as [string, string][])
      : []),
    ...(u.model_calls && u.prompt_versions
      ? ([["Prompt versions", Object.entries(u.prompt_versions).map(([role, version]) => `${role} ${version}`).join(", ")]] as [string, string][])
      : []),
    ["Evidence cutoff", `${moment(id.data_cutoff)} UTC`],
  ];
  return (
    <>
      <Block title="How this result was made">
        <p className="lead">{mode.text}</p>
        <dl className="facts usage">
          {facts.map(([name, value]) => (
            <div key={name}>
              <dt>{name}</dt>
              <dd>{value}</dd>
            </div>
          ))}
        </dl>
        {id.degraded_reasons.length > 0 && <Points items={id.degraded_reasons.map(asSentence)} />}
        <div className="actions">
          <a className="btn small" href={run + "/trace"} target="_blank" rel="noreferrer">
            Trace <ArrowUpRight size={14} aria-hidden="true" />
          </a>
          <a className="btn small" href={run + "/usage"} target="_blank" rel="noreferrer">
            Usage <ArrowUpRight size={14} aria-hidden="true" />
          </a>
          <a className="btn small ghost" href={base + "/report.md"} download>
            Markdown report
          </a>
        </div>
      </Block>
      {p.ai_contribution && (
        <Block title="What the model did">
          {attempts.length > 0 && <p>{p.ai_contribution.statement}</p>}
          {attempts.map((a, n) => (
            <Asked key={n} attempt={a} cites={cites} />
          ))}
          {silent.map((r) => (
            <Line key={r.role} name={r.role.charAt(0).toUpperCase() + r.role.slice(1)} state={asTitle(r.status)}>
              {asSentence(r.summary)} {cites(r.decision?.result_ids ?? [])}
            </Line>
          ))}
        </Block>
      )}
      {suggested.length > 0 && (
        <Block title="Checks that the model suggested">
          {suggested.map((s) => (
            <Line key={s.key} name={s.check} state={asTitle(s.outcome)}>
              {s.capability} on {s.resource}
              {s.reason && `. ${asSentence(s.reason)}`}
            </Line>
          ))}
        </Block>
      )}
      {narrative.length > 0 && (
        <Block title="Written summary" note={narrative.some((line) => line.source === "model") ? "Ordered by the model, checked by rules" : "Written by rules"}>
          <Points items={narrative.map((line) => <>{asSentence(line.text)} {cites(line.cites)}</>)} />
        </Block>
      )}
      <Block title="Coverage and stop reason">
        <p>{i.stop_reason ? asSentence(i.stop_reason) : "No stop reason was recorded."}</p>
        <Points items={[...i.coverage_gaps, ...i.skipped_checks, ...(i.coverage_notes ?? [])].map(asSentence)} />
        {i.loops.map((l, n) => (
          <Line key={n} name={l.unresolved_question} state="Looked again">
            {l.read_requested}. {asSentence(l.result)}
          </Line>
        ))}
      </Block>
    </>
  );
}
