import * as Tabs from "@radix-ui/react-tabs";
import { RefreshCw } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { Button } from "../components/Button";
import { Notice } from "../components/Notice";
import { ActiveCard } from "./ActiveCard";
import { BrowsePanel } from "./BrowsePanel";
import { DeleteDialog } from "./DeleteDialog";
import { EngineActions, EngineBar, engineState } from "./EngineBar";
import { modelsApi, problemText } from "./api";
import { useDownloads, useModelData, useVerification } from "./hooks";
import { ModelDetails } from "./ModelDetails";
import { ModelRow, type RowActions } from "./ModelRow";
import { OnlinePanel, type Online } from "./OnlinePanel";
import { Toast } from "./Toast";
import type { ActiveState, CatalogModel, Connection } from "./types";
import { serviceOf } from "./services";
import { fromCatalogue, fromInstalled, type CardModel } from "./view";
import { VerifyDialog } from "./VerifyDialog";
import list from "./ModelRow.module.css";
import styles from "./ModelsPage.module.css";

const SLOT_LABEL: Record<string, string> = {
  best: "Best for this machine",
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
    <div className={`page ${styles.page}`}>
      <div className="page-head">
        <div>
          <h1>Model</h1>
          <p>The model Tracer uses for new investigations. Only an administrator can change it.</p>
        </div>
      </div>
      {failed ? <Notice kind="error" title="Could not load the active model" /> : <ActiveCard state={state} />}
    </div>
  );
}

export function ModelsPage({ onOpenIncident }: { onOpenIncident: (incidentId: string) => void }) {
  const data = useModelData();
  const [tab, setTab] = useState("installed");
  const [tabChosen, setTabChosen] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [testing, setTesting] = useState<{ name: string; display: string; provider?: string } | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [connections, setConnections] = useState<Connection[] | null>(null);
  const [version, setVersion] = useState(0);
  const [deleting, setDeleting] = useState<CardModel | null>(null);
  const [busyName, setBusyName] = useState<string | null>(null);
  const [runningSample, setRunningSample] = useState(false);
  const dismiss = useCallback(() => setMessage(null), []);
  const reload = data.reload;
  const downloads = useDownloads(
    useCallback(() => {
      setMessage("Download finished. Test the model before using it.");
      void reload();
    }, [reload]),
  );
  const refresh = useCallback(() => {
    setVersion((n) => n + 1);
    void reload();
  }, [reload]);
  const verification = useVerification(refresh);

  const locked = Boolean(data.active?.locked || data.status?.locked);
  const offline = Boolean(data.status?.offline);
  const downloadsAllowed = connections?.find((c) => c.connection_id === "model_downloads")?.allowed ?? true;
  const blocked = offline ? "Downloads are off because this system is offline." : downloadsAllowed ? null : "Model downloads are turned off in Settings.";

  useEffect(() => {
    if (!data.loading && !tabChosen) setTab(data.active?.active?.provider && serviceOf(data.active.active.provider) ? "online" : data.installed.length > 0 ? "installed" : "recommended");
  }, [data.loading, data.active, data.installed.length, tabChosen]);
  const answering = data.status !== null;
  useEffect(() => {
    void modelsApi
      .connections()
      .then((found) => setConnections(found.connections))
      .catch(() => setConnections([]));
  }, [answering]);

  const catalogue = data.catalogue?.models ?? [];
  const picks = data.catalogue?.recommendations ?? { best: null, faster: null, higher_quality: null };
  const installedCards = data.installed.map((model) => fromInstalled(model, catalogue));
  const recommendedCards = catalogue.map((model) => fromCatalogue(model, data.installed, slotFor(model, picks)));

  const download = (model: CardModel) => void downloads.start(model.name);
  const test = ({ name, display, provider }: { name: string; display: string; provider?: string }) => {
    setTesting({ name, display, provider });
    void verification.run(name, provider);
  };
  const closeTest = () => {
    setTesting(null);
    verification.reset();
  };
  const activate = async (name: string, provider?: string) => {
    setBusyName(name);
    setProblem(null);
    try {
      await modelsApi.activate(name, provider);
      setMessage(`${name} is now the active model. New investigations will use it.`);
      closeTest();
      refresh();
    } catch (error) {
      setProblem(problemText(error));
    } finally {
      setBusyName(null);
    }
  };
  const confirmDelete = async () => {
    if (!deleting) return;
    setBusyName(deleting.name);
    try {
      await modelsApi.remove(deleting.name);
      setMessage(`${deleting.display} was deleted.`);
      setDeleting(null);
      await reload();
    } catch (error) {
      setProblem(problemText(error));
      setDeleting(null);
    } finally {
      setBusyName(null);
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

  const engine = engineState(data.status);
  const actions: RowActions = {
    readOnly: locked,
    downloadBlocked: blocked ?? (engine === "running" ? null : "Ollama has to run before a model can be downloaded."),
    needsEngine: !blocked && engine !== "running",
    busyName,
    download: downloads.download,
    onDownload: download,
    onCancel: () => void downloads.cancel(),
    onTest: test,
    onActivate: (model) => void activate(model.name),
  };
  const show = (next: string) => {
    setTab(next);
    setTabChosen(true);
    setSelected(null);
  };
  const browser = (models: CardModel[]) => {
    const chosen = models.find((m) => m.key === selected) ?? models.find((m) => m.active) ?? models[0];
    return (
      <div className={styles.split}>
        <div className={list.list}>
          {models.map((model) => (
            <ModelRow key={model.key} model={model} selected={model === chosen} onSelect={() => setSelected(model.key)} {...actions} />
          ))}
        </div>
        {chosen && <ModelDetails model={chosen} hardware={data.hardware} readOnly={locked} onTest={test} onDelete={setDeleting} />}
      </div>
    );
  };
  const waiting = (
    <div className={list.list} aria-busy="true" aria-label="Loading models">
      {[0, 1, 2].map((n) => (
        <div key={n} className={list.skeleton} />
      ))}
    </div>
  );

  return (
    <div className={`page ${styles.page}`}>
      <div className="page-head">
        <div>
          <h1>Models</h1>
          <p>Choose, test and switch the model that Tracer uses.</p>
        </div>
      </div>
      {locked && (
        <Notice kind="locked" title="Changes are turned off">
          The model is pinned for this evaluation, so it cannot be changed here. Every result records the exact model and digest.
        </Notice>
      )}
      {offline && (
        <Notice kind="offline" title="Offline mode">
          Downloads and catalogue search are turned off. Models already installed can still be tested and used.
        </Notice>
      )}
      {data.problem && (
        <Notice
          kind="error"
          title="Model manager unavailable"
          action={<Button size="sm" icon={<RefreshCw size={14} aria-hidden="true" />} onClick={() => void reload()}>Try again</Button>}
        >
          {data.problem}
        </Notice>
      )}
      {problem && <Notice kind="error" title="That did not work">{problem}</Notice>}
      {downloads.error && <Notice kind="error" title="Download could not start">{downloads.error}</Notice>}
      <div className={styles.now}>
        <ActiveCard state={data.active} onRunSample={data.active?.active ? () => void runSample() : undefined} runningSample={runningSample} />
        {data.status && <EngineBar status={data.status} hardware={data.hardware} onChange={() => void reload()} />}
      </div>
      <Tabs.Root value={tab} onValueChange={show}>
        <Tabs.List className={styles.tabs} aria-label="Model lists">
          <Tabs.Trigger value="installed" className={styles.tab}>
            Installed {!data.loading && <small>{data.installed.length}</small>}
          </Tabs.Trigger>
          <Tabs.Trigger value="recommended" className={styles.tab}>Recommended</Tabs.Trigger>
          <Tabs.Trigger value="browse" className={styles.tab}>Browse</Tabs.Trigger>
          <Tabs.Trigger value="online" className={styles.tab}>Online</Tabs.Trigger>
        </Tabs.List>
        <Tabs.Content value="installed" className={styles.content}>
          {data.loading ? (
            waiting
          ) : installedCards.length > 0 ? (
            browser(installedCards)
          ) : engine && engine !== "running" && data.status ? (
            <div className="blank">
              <h2>{engine === "missing" ? "Install Ollama to run models here" : engine === "starting" ? "Ollama is starting" : "Start Ollama to see your models"}</h2>
              <p>Tracer also works without a model, or with an online one.</p>
              <div className="actions">
                <EngineActions status={data.status} onChange={() => void reload()} primary />
                <Button size="sm" onClick={() => show("online")}>Use an online model</Button>
              </div>
            </div>
          ) : (
            <div className="blank">
              <h2>No models installed yet</h2>
              <p>Download one from the recommended list. Tracer will test it before it is ever used.</p>
              <Button variant="primary" onClick={() => show("recommended")}>See recommended models</Button>
            </div>
          )}
        </Tabs.Content>
        <Tabs.Content value="recommended" className={styles.content}>
          {data.hardware && <p className={styles.summary}>{data.hardware.verdict.text}</p>}
          {data.loading ? (
            waiting
          ) : recommendedCards.length === 0 ? (
            <Notice kind="warning" title="No catalogue available">The curated list could not be loaded.</Notice>
          ) : (
            browser(recommendedCards)
          )}
        </Tabs.Content>
        <Tabs.Content value="browse" className={styles.content}>
          <BrowsePanel offline={offline} installed={data.installed} actions={actions} />
        </Tabs.Content>
        <Tabs.Content value="online" className={styles.content}>
          <OnlinePanel
            connections={connections}
            readOnly={locked}
            busyName={busyName}
            version={version}
            onChange={setConnections}
            onTest={(model: Online) => test(model)}
            onActivate={(model: Online) => void activate(model.name, model.provider)}
          />
        </Tabs.Content>
      </Tabs.Root>
      <VerifyDialog
        name={testing?.name ?? null}
        display={testing?.display ?? ""}
        provider={testing?.provider}
        control={verification}
        canActivate={!locked}
        onActivate={(name) => void activate(name, testing?.provider)}
        onClose={closeTest}
      />
      <DeleteDialog
        target={deleting ? { name: deleting.name, display: deleting.display, size: deleting.size } : null}
        busy={busyName === deleting?.name}
        onConfirm={() => void confirmDelete()}
        onCancel={() => setDeleting(null)}
      />
      <Toast message={message} onDismiss={dismiss} />
    </div>
  );
}
