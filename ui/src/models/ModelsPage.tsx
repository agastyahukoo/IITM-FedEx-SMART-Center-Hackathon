import { ArrowRight, CircleArrowUp, RefreshCw, Search, X } from "lucide-react";
import { type CSSProperties, useCallback, useEffect, useMemo, useState } from "react";
import { Button } from "../components/Button";
import { ModelLogo } from "../components/ModelLogo";
import { Notice } from "../components/Notice";
import { ProgressBar } from "../components/ProgressBar";
import { Page } from "../shell/Page";
import { ActiveCard } from "./ActiveCard";
import { modelsApi, problemText } from "./api";
import { DeleteDialog } from "./DeleteDialog";
import { EngineActions, engineState } from "./Engine";
import { Finder } from "./Finder";
import { useFlow } from "./flow";
import { familyOf, formatBytes, formatEta, formatGigabytes, formatSpeed, isRunning } from "./format";
import { GetButton, type Getting } from "./GetButton";
import { useDownloads, useModelData } from "./hooks";
import { FoundDetails, ModelDetails, ModelSheet } from "./ModelSheet";
import { kindOf, PROVIDERS } from "./services";
import { Sheet } from "./Sheet";
import { answering, ProviderPanel, providerState, ServersPanel } from "./Sources";
import { about, StoreCard } from "./StoreCard";
import { Toast } from "./Toast";
import type { ActiveState, CatalogModel, Hardware, ServiceStatus } from "./types";
import { useSources, type SourceData } from "./useSources";
import { fromCatalogue, fromInstalled, type CardModel } from "./view";
import styles from "./Store.module.css";

const SLOT_LABEL: Record<string, string> = {
  best: "Best for this computer",
  faster: "Faster",
  higher_quality: "Higher quality",
};

function slotFor(model: CatalogModel, picks: Record<string, string | null>): string | null {
  const slot = Object.entries(picks).find(([, id]) => id === model.id)?.[0];
  return slot ? (SLOT_LABEL[slot] ?? null) : null;
}

export function ReadOnlyModel() {
  const [state, setState] = useState<ActiveState | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    void modelsApi.active().then(setState).catch(() => setFailed(true));
  }, []);
  return (
    <Page title="Model" className={styles.page}>
      <p className="intro">The model Tracer uses for new investigations. Only an administrator can change it.</p>
      {failed ? <Notice kind="error" title="Could not load the active model" /> : <ActiveCard state={state} />}
    </Page>
  );
}

function machineOf(hardware: Hardware | null): string {
  if (!hardware) return "";
  const gpu = hardware.gpus[0];
  return [
    gpu ? `${gpu.name.replace(/^NVIDIA (GeForce )?/, "")}, ${formatGigabytes(gpu.vram_free_mb / 1024)} free` : "No graphics card",
    `${formatGigabytes(hardware.ram_free_gb)} memory free`,
    `${formatGigabytes(hardware.disk_free_gb)} disk free`,
  ].join(" · ");
}

interface Tile {
  id: string;
  vendor: string;
  label: string;
  said: string;
  on: boolean;
}

export function tilesOf(data: SourceData, active: ActiveState | null): Tile[] {
  const using = active?.active?.provider;
  const found = data.servers?.servers.filter(answering) ?? [];
  const servers: Tile = {
    id: "servers",
    vendor: found[0] ? kindOf(found[0]).vendor : "llamacpp",
    label: found.length === 1 && found[0] ? kindOf(found[0]).label : "Model servers",
    on: found.length > 0,
    said: found.some((s) => s.server_id === using) ? "In use" : found.length ? (found.length === 1 ? "Running" : `${found.length} running`) : "llama.cpp, vLLM, LM Studio",
  };
  return [
    ...PROVIDERS.map((p) => ({ provider: p, state: providerState(data, p, using) }))
      .filter(({ state }) => state.offered)
      .map(({ provider, state }) => ({ id: provider.id, vendor: provider.vendor, label: provider.label, on: state.on, said: state.said })),
    ...(data.servers ? [servers] : []),
  ];
}

export function ModelsPage({ onOpenIncident }: { onOpenIncident: (incidentId: string) => void }) {
  const data = useModelData();
  const sources = useSources(data.status !== null);
  const [finding, setFinding] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [opened, setOpened] = useState<string | null>(null);
  const [ejecting, setEjecting] = useState<string | null>(null);
  const [source, setSource] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<CardModel | null>(null);
  const [removing, setRemoving] = useState(false);
  const [runningSample, setRunningSample] = useState(false);
  const dismiss = useCallback(() => setMessage(null), []);
  const reload = data.reload;
  const look = sources.reload;
  const flow = useFlow(
    useCallback((target) => setMessage(`Tracer now uses ${target.display}.`), []),
    useCallback(() => {
      void reload();
      void look();
    }, [reload, look]),
  );
  const prepare = flow.prepare;
  const downloads = useDownloads(
    useCallback(
      (name) => {
        void reload();
        void prepare({ name, display: name }).then(() => setMessage("Download finished."));
      },
      [reload, prepare],
    ),
  );

  const locked = Boolean(data.active?.locked || data.status?.locked);
  const offline = Boolean(data.status?.offline);
  const permitted = (id: string) => sources.data.connections.find((c) => c.connection_id === id)?.allowed ?? true;
  const engine = engineState(data.status);
  const blocked = offline
    ? "Downloads are off because this system is offline."
    : !permitted("model_downloads")
      ? "Model downloads are turned off in Settings."
      : engine !== "running"
        ? "Ollama has to run before a model can be downloaded."
        : null;

  const catalogue = data.catalogue?.models ?? [];
  const picks = data.catalogue?.recommendations ?? { best: null, faster: null, higher_quality: null };
  const installed = data.installed.map((model) => fromInstalled(model, catalogue));
  const shelf = useMemo(() => {
    const order = (card: CardModel) => Object.values(SLOT_LABEL).indexOf(card.badge ?? "") >>> 0;
    return catalogue.map((model) => fromCatalogue(model, data.installed, slotFor(model, picks))).sort((a, b) => order(a) - order(b));
  }, [catalogue, data.installed, picks]);
  const offered = shelf.filter((card) => !card.installed && card.fit?.verdict !== "wont_fit");
  const suggested = offered.slice(0, 3);
  const everything = [...installed, ...shelf.filter((card) => !card.installed)];
  const open = everything.find((card) => card.name === opened);

  const failed = flow.work?.phase === "failed" && !flow.work.target.provider ? flow.work.target.name : null;
  useEffect(() => {
    if (!failed) return;
    setFinding(false);
    setOpened(failed);
  }, [failed]);
  const getting: Getting = {
    locked,
    blocked,
    download: downloads.download,
    work: flow.work,
    onBlocked: offline || finding ? undefined : (model) => setOpened(model.name),
    onGet: (model) => void downloads.start(model.name),
    onCancel: () => void downloads.cancel(),
    onUse: (model) => void flow.use({ name: model.name, display: model.display }, model.verified),
  };
  const sheet = { status: data.status, engineReady: engine === "running", onEngine: () => void reload(), getting };
  const eject = async (model: { name: string; display: string; held: number }) => {
    setEjecting(model.name);
    setProblem(null);
    try {
      await modelsApi.eject(model.name);
      setMessage(`${model.display} was ejected. ${formatBytes(model.held)} of memory is free again.`);
      await reload();
    } catch (error) {
      setProblem(problemText(error));
    } finally {
      setEjecting(null);
    }
  };
  const confirmDelete = async () => {
    if (!deleting) return;
    setRemoving(true);
    try {
      await modelsApi.remove(deleting.name);
      setMessage(`${deleting.display} was deleted.`);
      setOpened(null);
      await reload();
    } catch (error) {
      setProblem(problemText(error));
    } finally {
      setDeleting(null);
      setRemoving(false);
    }
  };
  const runSample = async () => {
    setRunningSample(true);
    try {
      const incident = await modelsApi.runSample();
      if (incident) onOpenIncident(incident);
      else setRunningSample(false);
    } catch (error) {
      setProblem(problemText(error));
      setRunningSample(false);
    }
  };
  const tiles = tilesOf(sources.data, data.active);
  const provider = PROVIDERS.find((p) => p.id === source);
  const tile = tiles.find((t) => t.id === source);
  const loaded = installed.find((m) => m.held > 0 && m.active);
  const job = isRunning(downloads.download) ? downloads.download : null;
  const change = async () => {
    await Promise.all([look(), reload()]);
  };

  return (
    <Page
      title="Models"
      className={styles.page}
      actions={
        <button type="button" className={styles.find} onClick={() => setFinding(true)}>
          <Search size={15} aria-hidden="true" />
          Search for a model
        </button>
      }
    >
      {locked && (
        <Notice kind="locked" title="Changes are turned off">
          The model is pinned for this evaluation, so it cannot be changed here.
        </Notice>
      )}
      {offline && (
        <Notice kind="offline" title="Offline mode">
          Downloads and search are off. Models on this computer still work.
        </Notice>
      )}
      {data.problem && (
        <Notice kind="error" title="Model manager unavailable" action={<Button size="sm" icon={<RefreshCw size={14} aria-hidden="true" />} onClick={() => void reload()}>Try again</Button>}>
          {data.problem}
        </Notice>
      )}
      {(problem ?? downloads.error) && <Notice kind="error" title="That did not work">{problem ?? downloads.error}</Notice>}
      <ActiveCard
        state={data.active}
        onRunSample={data.active?.active ? () => void runSample() : undefined}
        runningSample={runningSample}
        held={locked ? 0 : loaded?.held}
        onEject={loaded && (() => void eject(loaded))}
        ejecting={loaded !== undefined && ejecting === loaded.name}
      />
      {!sources.loaded && !data.problem && (
        <section aria-hidden="true">
          <header>
            <h2>Claude, OpenAI and other services</h2>
          </header>
          <div className={styles.sources} style={{ "--row": 4, "--half": 2 } as CSSProperties}>
            {[0, 1, 2, 3].map((n) => (
              <div key={n} className={styles.skeleton} />
            ))}
          </div>
        </section>
      )}
      {sources.loaded && tiles.length > 0 && (
        <section aria-label="Claude, OpenAI and other services">
          <header>
            <h2>Claude, OpenAI and other services</h2>
          </header>
          <ul
            className={styles.sources}
            style={{ "--row": tiles.length, "--half": tiles.length % 2 && tiles.length > 1 ? 3 : 2 } as CSSProperties}
          >
            {tiles.map((t) => (
              <li key={t.id}>
                <button type="button" onClick={() => setSource(t.id)}>
                  <ModelLogo family={t.vendor} size={38} />
                  <strong>{t.label}</strong>
                  <small className={t.on ? styles.on : undefined}>{t.said}</small>
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}
      {(installed.length > 0 || job) && (
        <section aria-label="On this computer">
          <header>
            <h2>On this computer</h2>
            <p>{machineOf(data.hardware)}</p>
          </header>
          <ul className={styles.mine}>
            {job && !installed.some((m) => m.name === job.name) && (
              <li>
                <ModelLogo family={familyOf(job.name)} size={36} />
                <div className={styles.coming}>
                  <strong>{everything.find((m) => m.name === job.name)?.display ?? job.name}</strong>
                  <ProgressBar percent={job.percent} label={`Downloading ${job.name}`} />
                  <small>{job.total_bytes ? `${formatBytes(job.completed_bytes)} of ${formatBytes(job.total_bytes)} · ${formatSpeed(job.speed_bps)} · ${formatEta(job.eta_s)}` : job.phase}</small>
                </div>
                <button type="button" className="icon-btn" aria-label={`Cancel the download of ${job.name}`} onClick={() => void downloads.cancel()}>
                  <X size={16} aria-hidden="true" />
                </button>
              </li>
            )}
            {installed.map((model) => (
              <li key={model.key} aria-label={model.display}>
                <ModelLogo family={model.family} size={36} />
                <div>
                  <button type="button" onClick={() => setOpened(model.name)}>
                    <strong>{model.display}</strong>
                  </button>
                  <small>
                    {model.held > 0 && <em>{formatBytes(model.held)} in memory</em>}
                    {about(model)}
                  </small>
                </div>
                <span className={styles.get}>
                  {model.held > 0 && !locked && (
                    <Button size="sm" variant="ghost" icon={<CircleArrowUp size={15} aria-hidden="true" />} busy={ejecting === model.name} onClick={() => void eject(model)} aria-label={`Eject ${model.display}`}>
                      Eject
                    </Button>
                  )}
                  <GetButton model={model} {...getting} />
                </span>
              </li>
            ))}
          </ul>
        </section>
      )}
      <section aria-label="Suggested for this computer">
        <header>
          <h2>Suggested for this computer</h2>
          <button type="button" className={`link ${styles.all}`} onClick={() => setFinding(true)}>
            Browse all models
            <ArrowRight size={14} aria-hidden="true" />
          </button>
        </header>
        {data.status && engine !== "running" && !offline && !locked && <EngineNotice status={data.status} onChange={() => void reload()} />}
        {data.loading ? (
          <div className={styles.grid} aria-busy="true" aria-label="Loading models">
            {[0, 1, 2].map((n) => (
              <div key={n} className={styles.skeleton} />
            ))}
          </div>
        ) : suggested.length ? (
          <div className={styles.grid}>
            {suggested.map((model) => (
              <StoreCard key={model.key} model={model} onOpen={() => setOpened(model.name)} {...getting} />
            ))}
          </div>
        ) : (
          <p className="muted">{shelf.some((card) => card.installed) ? "The best models for this computer are already on it." : "None of Tracer's own models fits the free memory. Search for a smaller one, or use a service above."}</p>
        )}
      </section>
      {finding && (
        <Finder
          shelf={everything}
          closed={offline ? "Searching online is off in offline mode." : permitted("model_search") ? null : "Searching online is turned off under Settings, Network."}
          machine={machineOf(data.hardware)}
          onClose={() => setFinding(false)}
          pickDetails={(model) => <ModelDetails model={model} hardware={data.hardware} flow={flow} onDelete={setDeleting} onEject={(m) => void eject(m)} {...sheet} />}
          foundDetails={(item) => <FoundDetails item={item} installed={data.installed} {...sheet} />}
        />
      )}
      {open && <ModelSheet model={open} hardware={data.hardware} flow={flow} onDelete={setDeleting} onEject={(m) => void eject(m)} onClose={() => setOpened(null)} {...sheet} />}
      {tile && (
        <Sheet open logo={<ModelLogo family={tile.vendor} size={48} />} title={tile.label} note={provider?.note ?? "Runs models on this computer or in your network"} onClose={() => setSource(null)}>
          {provider && <ProviderPanel provider={provider} sources={sources.data} using={data.active?.active?.provider} flow={flow} locked={locked} onChange={change} />}
          {source === "servers" && sources.data.servers && <ServersPanel found={sources.data.servers} flow={flow} locked={locked} onChange={change} />}
        </Sheet>
      )}
      <DeleteDialog
        target={deleting ? { name: deleting.name, display: deleting.display, size: deleting.size } : null}
        busy={removing}
        onConfirm={() => void confirmDelete()}
        onCancel={() => setDeleting(null)}
      />
      <Toast message={message} onDismiss={dismiss} />
    </Page>
  );
}

function EngineNotice({ status, onChange }: { status: ServiceStatus; onChange: () => void }) {
  const state = engineState(status);
  return (
    <Notice title={state === "missing" ? "Ollama is missing" : state === "starting" ? "The model runner is starting" : "Start the model runner first"} action={<EngineActions status={status} onChange={onChange} primary />}>
      {state === "missing" ? "It runs the models on this computer, and it is free." : "Tracer runs the models on this computer with Ollama."}
    </Notice>
  );
}
