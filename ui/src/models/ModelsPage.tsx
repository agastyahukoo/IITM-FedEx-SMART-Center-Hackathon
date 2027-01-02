import { ChevronRight, RefreshCw, Search } from "lucide-react";
import { type CSSProperties, useCallback, useEffect, useMemo, useState } from "react";
import { Button } from "../components/Button";
import { ModelLogo } from "../components/ModelLogo";
import { Notice } from "../components/Notice";
import { Spinner } from "../components/Spinner";
import { Page } from "../shell/Page";
import { ActiveCard } from "./ActiveCard";
import { modelsApi, problemText } from "./api";
import { DeleteDialog } from "./DeleteDialog";
import { EngineActions, engineState } from "./Engine";
import { useFlow } from "./flow";
import { familyOf, formatGigabytes } from "./format";
import type { Getting } from "./GetButton";
import { useDownloads, useModelData } from "./hooks";
import { FoundSheet, ModelSheet } from "./ModelSheet";
import { kindOf, serviceOf } from "./services";
import { Sheet } from "./Sheet";
import { AgentPanel, answering, connected, ServersPanel, ServicePanel } from "./Sources";
import { StoreCard } from "./StoreCard";
import { Toast } from "./Toast";
import type { ActiveState, BrowseItem, CatalogModel, Hardware, ServiceStatus } from "./types";
import { useSources, type SourceData } from "./useSources";
import { useStoreSearch } from "./useStoreSearch";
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

export function tilesOf({ agents, connections, servers }: SourceData, active: ActiveState | null): Tile[] {
  const using = active?.active?.provider;
  const found = servers?.servers.filter(answering) ?? [];
  return [
    ...agents.map((a) => ({
      id: a.provider,
      vendor: serviceOf(a.provider)?.vendor ?? a.provider,
      label: a.label,
      on: a.allowed && a.signed_in,
      said: using === a.provider ? "In use" : !a.installed ? "Not installed" : !a.signed_in ? "Sign in needed" : a.allowed ? "Connected" : "Ready to connect",
    })),
    ...connections
      .filter((c) => c.needs_key)
      .map((c) => ({
        id: c.connection_id,
        vendor: serviceOf(c.connection_id)?.vendor ?? c.label,
        label: c.connection_id === "anthropic" ? "Claude API" : c.label,
        on: connected(c),
        said: using === c.connection_id ? "In use" : c.blocked ? "Not available" : connected(c) ? "Connected" : "Needs a key",
      })),
    ...(servers
      ? [
          {
            id: "servers",
            vendor: found[0] ? kindOf(found[0]).vendor : "llamacpp",
            label: found.length === 1 && found[0] ? kindOf(found[0]).label : "Model servers",
            on: found.length > 0,
            said: found.some((s) => s.server_id === using) ? "In use" : found.length ? `${found.length === 1 ? "Running" : `${found.length} running`}` : "llama.cpp, vLLM",
          },
        ]
      : []),
  ];
}

export function ModelsPage({ onOpenIncident }: { onOpenIncident: (incidentId: string) => void }) {
  const data = useModelData();
  const sources = useSources(data.status !== null);
  const [words, setWords] = useState("");
  const [message, setMessage] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [opened, setOpened] = useState<string | null>(null);
  const [item, setItem] = useState<BrowseItem | null>(null);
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
  const found = useStoreSearch(words, !offline && permitted("model_search"));

  const catalogue = data.catalogue?.models ?? [];
  const picks = data.catalogue?.recommendations ?? { best: null, faster: null, higher_quality: null };
  const installed = data.installed.map((model) => fromInstalled(model, catalogue));
  const shelf = useMemo(() => {
    const order = (card: CardModel) => Object.values(SLOT_LABEL).indexOf(card.badge ?? "") >>> 0;
    return catalogue.map((model) => fromCatalogue(model, data.installed, slotFor(model, picks))).sort((a, b) => order(a) - order(b));
  }, [catalogue, data.installed, picks]);
  const wanted = words.trim().toLowerCase();
  const matches = (card: CardModel) => `${card.display} ${card.name} ${card.family}`.toLowerCase().includes(wanted);
  const offered = shelf.filter((card) => !card.installed && matches(card));
  const fitting = offered.filter((card) => card.fit?.verdict !== "wont_fit");
  const tooLarge = offered.filter((card) => card.fit?.verdict === "wont_fit");
  const mine = installed.filter(matches);
  const open = [...installed, ...shelf].find((card) => card.name === opened);

  const failed = flow.work?.phase === "failed" && !flow.work.target.provider ? flow.work.target.name : null;
  useEffect(() => {
    if (failed) setOpened(failed);
  }, [failed]);
  const getting: Getting = {
    locked,
    blocked,
    download: downloads.download,
    work: flow.work,
    onBlocked: offline ? undefined : (model) => setOpened(model.name),
    onGet: (model) => void downloads.start(model.name),
    onCancel: () => void downloads.cancel(),
    onUse: (model) => void flow.use({ name: model.name, display: model.display }, model.verified),
  };
  const sheet = { status: data.status, engineReady: engine === "running", onEngine: () => void reload(), getting };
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
  const cards = (models: CardModel[]) => (
    <div className={styles.grid}>
      {models.map((model) => (
        <StoreCard key={model.key} model={model} onOpen={() => setOpened(model.name)} {...getting} />
      ))}
    </div>
  );
  const tiles = tilesOf(sources.data, data.active);
  const tile = tiles.find((t) => t.id === source);
  const agent = sources.data.agents.find((a) => a.provider === source);
  const service = sources.data.connections.find((c) => c.connection_id === source);
  const change = async () => {
    await Promise.all([look(), reload()]);
  };

  return (
    <Page
      title="Models"
      className={styles.page}
      actions={
        <label className="search">
          <Search size={15} aria-hidden="true" />
          <input type="search" aria-label="Search models" placeholder="Search for a model" value={words} onChange={(event) => setWords(event.target.value)} />
        </label>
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
      {!wanted && <ActiveCard state={data.active} onRunSample={data.active?.active ? () => void runSample() : undefined} runningSample={runningSample} />}
      {!wanted && !sources.loaded && !data.problem && (
        <section aria-hidden="true">
          <header>
            <h2>Use what you already have</h2>
          </header>
          <div className={styles.sources} style={{ "--row": 6, "--half": 3 } as CSSProperties}>
            {[0, 1, 2, 3, 4, 5].map((n) => (
              <div key={n} className={styles.skeleton} />
            ))}
          </div>
        </section>
      )}
      {!wanted && sources.loaded && tiles.length > 0 && (
        <section aria-label="Use what you already have">
          <header>
            <h2>Use what you already have</h2>
          </header>
          <ul
            className={styles.sources}
            style={{ "--row": Math.max(tiles.length, 4), "--half": tiles.length % 3 ? 2 : 3 } as CSSProperties}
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
      {mine.length > 0 && (
        <section aria-label="On this computer">
          <header>
            <h2>On this computer</h2>
          </header>
          {cards(mine)}
        </section>
      )}
      <section aria-label="Download to this computer">
        <header>
          <h2>{wanted ? "Recommended by Tracer" : "Download to this computer"}</h2>
          <p>{machineOf(data.hardware)}</p>
        </header>
        {data.status && engine !== "running" && !offline && !locked && <EngineNotice status={data.status} onChange={() => void reload()} />}
        {data.loading ? (
          <div className={styles.grid} aria-busy="true" aria-label="Loading models">
            {[0, 1, 2, 3].map((n) => (
              <div key={n} className={styles.skeleton} />
            ))}
          </div>
        ) : (
          cards(fitting)
        )}
        {!data.loading && !offered.length && <p className="muted">{wanted ? "No recommended model matches." : "Every recommended model is on this computer."}</p>}
        {tooLarge.length > 0 && (
          <details className={styles.large} open={Boolean(wanted) && !fitting.length}>
            <summary>
              {tooLarge.length} {tooLarge.length === 1 ? "model is" : "models are"} too large for this computer
            </summary>
            {cards(tooLarge)}
          </details>
        )}
      </section>
      {wanted.length > 1 && !offline && (
        <section aria-label="More models">
          <header>
            <h2>More from Ollama and Hugging Face</h2>
          </header>
          {!permitted("model_search") && <p className="muted">Searching other libraries is turned off in Settings.</p>}
          {found.looking && !found.items.length && <Spinner label="Searching" />}
          {found.problem && <Notice kind="error" title="The search did not work">{found.problem}</Notice>}
          {!found.looking && !found.problem && !found.items.length && permitted("model_search") && <p className="muted">Nothing else matches.</p>}
          {found.items.length > 0 && (
            <ul className={styles.found} aria-label="Search results">
              {found.items.map((result) => (
                <li key={`${result.source}/${result.name ?? result.repo ?? result.title}`}>
                  <button type="button" onClick={() => setItem(result)}>
                    <ModelLogo family={familyOf(result.repo ?? result.name ?? result.title)} size={34} />
                    <span>
                      {result.title}
                      <small>
                        {result.source === "huggingface" ? "Hugging Face" : "Ollama library"}
                        {result.downloads !== undefined && ` · ${result.downloads.toLocaleString()} downloads`}
                      </small>
                    </span>
                    <ChevronRight size={16} aria-hidden="true" />
                  </button>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}
      {open && <ModelSheet model={open} hardware={data.hardware} flow={flow} onDelete={setDeleting} onClose={() => setOpened(null)} {...sheet} />}
      {item && <FoundSheet key={item.name ?? item.repo} item={item} installed={data.installed} onClose={() => setItem(null)} {...sheet} />}
      {tile && (
        <Sheet open logo={<ModelLogo family={tile.vendor} size={56} />} title={tile.label} note={service?.purpose ?? "Runs models on this computer or in your network"} onClose={() => setSource(null)}>
          {agent && <AgentPanel agent={agent} flow={flow} locked={locked} onChange={change} />}
          {!agent && service && <ServicePanel service={service} flow={flow} locked={locked} onChange={change} />}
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
    <Notice title={state === "missing" ? "One step first: install Ollama" : state === "starting" ? "Ollama is starting" : "Start Ollama to download models"} action={<EngineActions status={status} onChange={onChange} primary />}>
      It is free and runs models on this computer.
    </Notice>
  );
}
