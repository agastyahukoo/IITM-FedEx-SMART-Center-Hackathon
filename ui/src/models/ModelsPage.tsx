import * as Tabs from "@radix-ui/react-tabs";
import { RefreshCw, ShieldCheck } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { Button } from "../components/Button";
import { Notice } from "../components/Notice";
import { formatGigabytes } from "./format";
import { ActiveCard } from "./ActiveCard";
import { BrowsePanel } from "./BrowsePanel";
import { DeleteDialog } from "./DeleteDialog";
import { modelsApi, problemText } from "./api";
import { useDownloads, useModelData, useVerification } from "./hooks";
import { ModelCard } from "./ModelCard";
import { Toast } from "./Toast";
import type { ActiveState, CatalogModel } from "./types";
import { fromCatalogue, fromInstalled, type CardModel } from "./view";
import { VerifyDialog } from "./VerifyDialog";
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
    <main className={styles.page}>
      <h1>Model</h1>
      <p className={styles.lead}>The model Tracer uses for new investigations. Only an administrator can change it.</p>
      {failed ? <Notice kind="error" title="Could not load the active model" /> : <ActiveCard state={state} />}
    </main>
  );
}

export function ModelsPage({ onOpenIncident }: { onOpenIncident: (incidentId: string) => void }) {
  const data = useModelData();
  const [tab, setTab] = useState("installed");
  const [tabChosen, setTabChosen] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [testing, setTesting] = useState<CardModel | null>(null);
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
  const verification = useVerification(reload);

  const locked = Boolean(data.active?.locked || data.status?.locked);
  const offline = Boolean(data.status?.offline);
  const blocked = offline ? "Downloads are off because this system is offline." : null;

  useEffect(() => {
    if (!data.loading && !tabChosen) setTab(data.installed.length > 0 ? "installed" : "recommended");
  }, [data.loading, data.installed.length, tabChosen]);

  const catalogue = data.catalogue?.models ?? [];
  const picks = data.catalogue?.recommendations ?? { best: null, faster: null, higher_quality: null };
  const installedCards = data.installed.map((model) => fromInstalled(model, catalogue));
  const recommendedCards = catalogue.map((model) => fromCatalogue(model, data.installed, slotFor(model, picks)));

  const download = (model: CardModel) => void downloads.start(model.name);
  const test = (model: CardModel) => {
    setTesting(model);
    void verification.run(model.name);
  };
  const closeTest = () => {
    setTesting(null);
    verification.reset();
  };
  const activate = async (name: string) => {
    setBusyName(name);
    setProblem(null);
    try {
      await modelsApi.activate(name);
      setMessage(`${name} is now the active model. New investigations will use it.`);
      closeTest();
      await reload();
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
      onOpenIncident((await modelsApi.runSample()).incident_id);
    } catch (error) {
      setProblem(problemText(error));
      setRunningSample(false);
    }
  };

  const card = (model: CardModel) => (
    <ModelCard
      key={model.key}
      model={model}
      download={downloads.download?.name === model.name ? downloads.download : null}
      readOnly={locked}
      downloadBlocked={blocked}
      busy={busyName === model.name}
      onDownload={download}
      onCancel={() => void downloads.cancel()}
      onTest={test}
      onActivate={(item) => void activate(item.name)}
      onDelete={setDeleting}
    />
  );

  return (
    <main className={styles.page}>
      <div className={styles.heading}>
        <div>
          <h1>Models</h1>
          <p className={styles.lead}>Choose, test and switch the model Tracer uses. Everything runs on this machine.</p>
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
      <ActiveCard state={data.active} onRunSample={data.active?.active ? () => void runSample() : undefined} runningSample={runningSample} />
      <Tabs.Root value={tab} onValueChange={(value) => { setTab(value); setTabChosen(true); }}>
        <Tabs.List className={styles.tabs} aria-label="Model lists">
          <Tabs.Trigger value="installed" className={styles.tab}>Installed{data.loading ? "" : ` (${data.installed.length})`}</Tabs.Trigger>
          <Tabs.Trigger value="recommended" className={styles.tab}>Recommended</Tabs.Trigger>
          <Tabs.Trigger value="browse" className={styles.tab}>Browse</Tabs.Trigger>
        </Tabs.List>
        <Tabs.Content value="installed" className={styles.content}>
          {data.loading ? (
            <div className={styles.grid} aria-busy="true" aria-label="Loading models">
              {[0, 1].map((n) => <div key={n} className={styles.skeleton} />)}
            </div>
          ) : installedCards.length === 0 ? (
            <div className={styles.empty}>
              <ShieldCheck size={30} aria-hidden="true" />
              <h3>No models installed yet</h3>
              <p>Download one from the recommended list. Tracer will test it before it is ever used.</p>
              <Button variant="primary" onClick={() => { setTab("recommended"); setTabChosen(true); }}>See recommended models</Button>
            </div>
          ) : (
            <div className={styles.grid}>{installedCards.map(card)}</div>
          )}
        </Tabs.Content>
        <Tabs.Content value="recommended" className={styles.content}>
          {data.hardware && (
            <p className={styles.summary}>
              {data.hardware.verdict.text} Free memory: {formatGigabytes(data.hardware.gpus[0] ? data.hardware.gpus[0].vram_free_mb / 1024 : data.hardware.ram_free_gb)}
              {data.hardware.gpus[0] ? " on the GPU" : " of RAM"}.
            </p>
          )}
          {data.loading ? (
            <div className={styles.grid} aria-busy="true" aria-label="Loading models">
              {[0, 1, 2].map((n) => <div key={n} className={styles.skeleton} />)}
            </div>
          ) : recommendedCards.length === 0 ? (
            <Notice kind="warning" title="No catalogue available">The curated list could not be loaded.</Notice>
          ) : (
            <div className={styles.grid}>{recommendedCards.map(card)}</div>
          )}
        </Tabs.Content>
        <Tabs.Content value="browse" className={styles.content}>
          <BrowsePanel
            offline={offline}
            installed={data.installed}
            download={downloads.download}
            downloadBusy={false}
            readOnly={locked}
            onDownload={download}
            onCancel={() => void downloads.cancel()}
            onTest={test}
            onActivate={(item) => void activate(item.name)}
            onDelete={setDeleting}
          />
        </Tabs.Content>
      </Tabs.Root>
      <VerifyDialog
        name={testing?.name ?? null}
        display={testing?.display ?? ""}
        control={verification}
        canActivate={!locked}
        onActivate={(name) => void activate(name)}
        onClose={closeTest}
      />
      <DeleteDialog
        target={deleting ? { name: deleting.name, display: deleting.display, size: deleting.size } : null}
        busy={busyName === deleting?.name}
        onConfirm={() => void confirmDelete()}
        onCancel={() => setDeleting(null)}
      />
      <Toast message={message} onDismiss={dismiss} />
    </main>
  );
}
