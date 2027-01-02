import { CircleArrowUp, ExternalLink, FlaskConical, Trash2 } from "lucide-react";
import { useEffect, useState } from "react";
import { Button } from "../components/Button";
import { FitBadge } from "../components/FitBadge";
import { Gauge } from "../components/Gauge";
import { ModelLogo } from "../components/ModelLogo";
import { Notice } from "../components/Notice";
import { Spinner } from "../components/Spinner";
import { modelsApi, problemText } from "./api";
import { EngineActions } from "./Engine";
import { sameTarget, type Flow } from "./flow";
import { FIT_LABEL, formatBytes, formatCount, formatDate, formatEta, formatGigabytes, formatSpeed, isRunning } from "./format";
import { GetButton, type Getting } from "./GetButton";
import { Sheet } from "./Sheet";
import type { BrowseItem, Hardware, InstalledModel, ServiceStatus } from "./types";
import { VerifyChecklist } from "./VerifyChecklist";
import { fromBrowse, orderVersions, type CardModel } from "./view";
import styles from "./Store.module.css";

const FIRST = 6;

interface Shared {
  status: ServiceStatus | null;
  engineReady: boolean;
  onEngine: () => void;
  getting: Getting;
}

function EngineFirst({ status, onEngine }: { status: ServiceStatus; onEngine: () => void }) {
  return (
    <Notice
      title={status.ollama_state === "missing" ? "Ollama is missing" : "Start the model runner first"}
      below={<EngineActions status={status} onChange={onEngine} primary />}
    >
      Tracer runs models on this computer with Ollama, a free program. It sees it as soon as it runs.
    </Notice>
  );
}

function Going({ getting, name }: { getting: Getting; name: string }) {
  const job = getting.download?.name === name ? getting.download : null;
  if (job?.state === "failed")
    return (
      <Notice kind="error" title="The download did not finish">
        {job.error}
      </Notice>
    );
  if (!job || !isRunning(job)) return null;
  return (
    <p className="muted" aria-live="polite">
      {job.total_bytes ? `${formatBytes(job.completed_bytes)} of ${formatBytes(job.total_bytes)} · ${formatSpeed(job.speed_bps)} · ${formatEta(job.eta_s)}` : job.phase}
    </p>
  );
}

interface Own extends Shared {
  model: CardModel;
  hardware: Hardware | null;
  flow: Flow;
  onDelete: (model: CardModel) => void;
  onEject: (model: CardModel) => void;
}

export function ModelSheet({ onClose, ...own }: Own & { onClose: () => void }) {
  return (
    <Sheet open logo={<ModelLogo family={own.model.family} size={48} />} title={own.model.display} note={own.model.subtitle} onClose={onClose}>
      <ModelDetails {...own} />
    </Sheet>
  );
}

/** Everything about one model that is on this computer or on Tracer's own list. */
export function ModelDetails({ model, hardware, flow, onDelete, onEject, status, engineReady, onEngine, getting }: Own) {
  const gpu = hardware?.gpus[0];
  const onGpu = gpu && model.fit?.verdict === "gpu";
  const free = onGpu ? gpu.vram_free_mb / 1024 : (hardware?.ram_free_gb ?? 0);
  const work = sameTarget(flow.work, { name: model.name }) ? flow.work : null;
  return (
    <>
      {model.note && <p>{model.note}</p>}
      {!model.installed && !engineReady && status && !getting.locked && !status.offline && <EngineFirst status={status} onEngine={onEngine} />}
      <div className={styles.primary}>
        <GetButton model={model} large {...getting} />
        <Going getting={getting} name={model.name} />
        {engineReady && !model.installed && getting.blocked && (
          <p className="muted">
            {getting.blocked} <a href="#/account/network">Open the network settings</a>
          </p>
        )}
      </div>
      {work && (work.job || work.problem) && (
        <section aria-label="Test">
          <h3>{work.phase === "failed" ? "The test did not pass" : "Testing the model"}</h3>
          <VerifyChecklist job={work.job} explain={false} />
          {work.problem && (
            <p className="callout" role="alert">
              {work.problem}
            </p>
          )}
        </section>
      )}
      {model.fit && hardware && (
        <div className={styles.room}>
          <FitBadge verdict={model.fit.verdict} />
          <Gauge
            label={onGpu ? "Video memory needed" : "Memory needed"}
            value={model.fit.estimate_gb}
            max={Math.max(free, model.fit.estimate_gb)}
            text={`${formatGigabytes(model.fit.estimate_gb)} of ${formatGigabytes(free)} free`}
            short={model.fit.estimate_gb > free}
          />
        </div>
      )}
      <dl className={styles.about}>
        {model.facts.map(([name, value]) => (
          <div key={name}>
            <dt>{name}</dt>
            <dd>{value}</dd>
          </div>
        ))}
        <div>
          <dt>{model.installed ? "On disk" : "Download"}</dt>
          <dd>{model.size}</dd>
        </div>
        <div>
          <dt>Licence</dt>
          <dd>
            {model.licence && model.licenceUrl ? (
              <a href={model.licenceUrl} target="_blank" rel="noreferrer">
                {model.licence} <ExternalLink size={12} aria-hidden="true" />
              </a>
            ) : (
              (model.licence ?? "Check the model page")
            )}
          </dd>
        </div>
      </dl>
      {model.installed && !getting.locked && (
        <div className="actions">
          <Button size="sm" variant="ghost" disabled={flow.work !== null && flow.work.phase !== "failed"} icon={<FlaskConical size={15} aria-hidden="true" />} onClick={() => void flow.prepare(model)}>
            Test {model.tested ? "again" : "only"}
          </Button>
          {model.held > 0 && (
            <Button size="sm" variant="ghost" icon={<CircleArrowUp size={15} aria-hidden="true" />} onClick={() => onEject(model)}>
              Eject, frees {formatBytes(model.held)}
            </Button>
          )}
          {!model.active && (
            <Button size="sm" variant="danger" icon={<Trash2 size={15} aria-hidden="true" />} onClick={() => onDelete(model)} aria-label={`Delete ${model.display}`}>
              Delete
            </Button>
          )}
        </div>
      )}
    </>
  );
}

/** A model found in a public library: its versions, the one to take first. */
export function FoundDetails({ item, installed, status, engineReady, onEngine, getting }: Shared & { item: BrowseItem; installed: InstalledModel[] }) {
  const [versions, setVersions] = useState<BrowseItem[] | null>(null);
  const [problem, setProblem] = useState("");
  const [all, setAll] = useState(false);
  const ref = item.source === "huggingface" ? (item.repo ?? item.title) : (item.name ?? item.title);
  useEffect(() => {
    let live = true;
    void modelsApi
      .variants(item.source, ref)
      .then((found) => live && setVersions(found.items))
      .catch((error: unknown) => live && setProblem(problemText(error, "The versions could not be loaded.")));
    return () => {
      live = false;
    };
  }, [item.source, ref]);
  const { best, ordered } = orderVersions((versions ?? []).map((v) => fromBrowse(v, installed)));
  const shown = all ? ordered : ordered.slice(0, FIRST);
  const facts = [
    item.downloads ? ["Downloads", formatCount(item.downloads)] : null,
    item.likes ? ["Likes", formatCount(item.likes)] : null,
    item.updated ? ["Updated", formatDate(item.updated)] : null,
    item.abilities?.length ? ["Can use", item.abilities.join(", ")] : null,
  ].filter((fact): fact is string[] => fact !== null);
  return (
    <>
      {item.summary && <p>{item.summary}</p>}
      {facts.length > 0 && (
        <dl className="facts">
          {facts.map(([name, value]) => (
            <div key={name}>
              <dt>{name}</dt>
              <dd>{value}</dd>
            </div>
          ))}
        </dl>
      )}
      {!engineReady && status && !getting.locked && <EngineFirst status={status} onEngine={onEngine} />}
      {problem && <Notice kind="error" title="That did not work">{problem}</Notice>}
      {!versions && !problem && <Spinner label="Loading versions" />}
      {versions && (
        <section aria-label="Versions">
          <h3>Versions</h3>
          {ordered.length === 0 && <p className="muted">No version with a known size was found.</p>}
          <ul className={styles.versions}>
            {shown.map((v) => (
              <li key={v.key}>
                <span>
                  {v.name.split(":").at(-1)}
                  <small>
                    {v.size}
                    {v === best && <em>Best for this computer</em>}
                  </small>
                </span>
                {v !== best && v.fit && v.fit.verdict !== "wont_fit" && <small>{FIT_LABEL[v.fit.verdict]}</small>}
                <GetButton model={v} prominent={v === best} {...getting} />
                <Going getting={getting} name={v.name} />
              </li>
            ))}
          </ul>
          {ordered.length > shown.length && (
            <button type="button" className="link" onClick={() => setAll(true)}>
              Show all {ordered.length} versions
            </button>
          )}
        </section>
      )}
      <p className={styles.caution}>This model is not on Tracer's own list, so check its licence first. Tracer tests every model before it is used.</p>
    </>
  );
}
