import { CheckCircle2, Circle, Loader2, X, XCircle } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { rehearsing } from "../api";
import { Button } from "../components/Button";
import { ModelLogo } from "../components/ModelLogo";
import { Notice } from "../components/Notice";
import { ProgressBar } from "../components/ProgressBar";
import { Spinner } from "../components/Spinner";
import { modelsApi, problemText } from "../models/api";
import { formatBytes, formatEta, formatSpeed, isRunning, shortDigest } from "../models/format";
import type { DownloadControl, VerificationControl } from "../models/hooks";
import type { CatalogModel } from "../models/types";
import { VerifyChecklist } from "../models/VerifyChecklist";
import { checkRows, plainFailure } from "../models/verifyText";
import { downloadTime } from "./plan";
import { StepFrame } from "./StepFrame";
import styles from "./Steps.module.css";

type Phase = "waiting" | "running" | "done" | "failed";

interface Props {
  name: string;
  entry: CatalogModel | undefined;
  installed: boolean;
  offline: boolean;
  downloads: DownloadControl;
  verification: VerificationControl;
  onBack: () => void;
  onChoose: () => void;
  onActivated: () => void;
}

const PHASE_ICON = { waiting: Circle, running: Loader2, done: CheckCircle2, failed: XCircle } as const;
const PHASE_TEXT = { waiting: "Waiting", running: "In progress", done: "Done", failed: "Failed" } as const;

function Phases({ download, test }: { download: Phase; test: Phase }) {
  return (
    <ol className={styles.phases} aria-label="Progress">
      {(
        [
          ["Download", download],
          ["Test", test],
        ] as const
      ).map(([label, phase]) => {
        const Icon = PHASE_ICON[phase];
        return (
          <li key={label} className={styles[`phase_${phase}`]}>
            <Icon size={18} aria-hidden="true" className={phase === "running" ? "spin" : undefined} />
            <span>{label}</span>
            <span className="unseen">: {PHASE_TEXT[phase]}</span>
          </li>
        );
      })}
    </ol>
  );
}

export function PrepareStep({ name, entry, installed, offline, downloads, verification, onBack, onChoose, onActivated }: Props) {
  const { download, ready } = downloads;
  const startedDownload = useRef(false);
  const startedTest = useRef<string | null>(null);
  const [activating, setActivating] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const display = entry?.display ?? name;
  const onDisk = installed || download?.state === "complete";
  const downloading = isRunning(download);
  const downloadStopped = !onDisk && (download?.state === "failed" || download?.state === "cancelled");
  const blocked = !onDisk && offline;

  useEffect(() => {
    if (!ready || startedDownload.current || onDisk || offline || downloading || downloadStopped) return;
    startedDownload.current = true;
    void downloads.start(name);
  }, [ready, onDisk, offline, downloading, downloadStopped, downloads, name]);

  useEffect(() => {
    if (!onDisk || startedTest.current === name) return;
    startedTest.current = name;
    void verification.run(name);
  }, [onDisk, name, verification]);

  const result = verification.job?.state === "done" ? verification.job.result : undefined;
  const passed = Boolean(result?.passed);
  const testFailed = (result !== undefined && !result.passed) || verification.job?.state === "error" || verification.error !== null;
  const failedCheck = result ? checkRows(result).find((check) => !check.passed) : undefined;
  const downloadPhase: Phase = onDisk ? "done" : downloadStopped || blocked || downloads.error ? "failed" : "running";
  const testPhase: Phase = !onDisk ? "waiting" : passed ? "done" : testFailed ? "failed" : "running";

  const retryDownload = () => {
    startedDownload.current = true;
    void downloads.start(name);
  };
  const activate = async () => {
    setActivating(true);
    setProblem(null);
    try {
      await modelsApi.activate(name);
      onActivated();
    } catch (error) {
      setProblem(problemText(error));
      setActivating(false);
    }
  };

  const title = passed
    ? `${display} is ready`
    : testFailed
      ? `${display} did not pass the test`
      : onDisk
        ? `Testing ${display}`
        : downloadPhase === "failed"
          ? "The download did not finish"
          : `Downloading ${display}`;
  const subtitle = passed
    ? "It answered, followed Tracer's strict format, and its exact version is recorded."
    : onDisk
      ? "Tracer asks the model a short question and checks that the answer is usable."
      : downloadPhase === "failed"
        ? "Nothing was installed. Try again, or choose another model."
        : rehearsing()
          ? "In this demo it takes a few seconds, and nothing is downloaded."
          : `The download keeps going if you leave this page. ${entry ? `Expect ${downloadTime(entry.size_gb)}.` : ""}`;
  const next = passed
    ? { label: "Use this model", onClick: () => void activate(), busy: activating }
    : testFailed
      ? { label: "Test again", onClick: () => void verification.run(name) }
      : downloadPhase === "failed" && !blocked
        ? { label: "Try the download again", onClick: retryDownload }
        : undefined;

  return (
    <StepFrame
      title={title}
      subtitle={subtitle}
      onBack={onBack}
      next={next}
      aside={(testFailed || downloadPhase === "failed") && <Button onClick={onChoose}>Choose a different model</Button>}
    >
      <div className={styles.downloadHead}>
        <ModelLogo family={entry?.family ?? name} vendor={entry?.vendor} size={44} />
        <div>
          <strong>{display}</strong>
          <small>{name}</small>
        </div>
        <Phases download={downloadPhase} test={testPhase} />
      </div>
      {!onDisk && !blocked && !downloadStopped && !downloads.error && (
        <div aria-live="polite" className={styles.progressBlock}>
          {download && download.total_bytes > 0 ? (
            <>
              <ProgressBar percent={download.percent} label={`Downloading ${display}`} />
              <div className={styles.stats}>
                <strong>{Math.round(download.percent)}%</strong>
                <span>{formatBytes(download.completed_bytes)} of {formatBytes(download.total_bytes)}</span>
                <span>{formatSpeed(download.speed_bps)}</span>
                <span>{formatEta(download.eta_s)}</span>
              </div>
            </>
          ) : (
            <Spinner label={download?.phase ?? "Starting the download…"} />
          )}
          {downloading && (
            <Button variant="ghost" size="sm" icon={<X size={15} aria-hidden="true" />} onClick={() => void downloads.cancel()}>
              Cancel download
            </Button>
          )}
        </div>
      )}
      {installed && !download && <p className={styles.quiet}>Already on this machine, so nothing was downloaded.</p>}
      {blocked && <Notice kind="offline" title="Downloads are off">This system is offline and the model is not installed. Choose an installed model instead.</Notice>}
      {downloadStopped && (
        <Notice kind={download?.state === "failed" ? "error" : "info"} title={download?.state === "failed" ? "The download failed" : "The download was cancelled"}>
          {download?.error ?? "The download stopped before it finished."}
        </Notice>
      )}
      {downloads.error && <Notice kind="error" title="The download could not start">{downloads.error}</Notice>}
      {onDisk && (
        <>
          {failedCheck && (
            <Notice kind="error" title={`Failed check: ${failedCheck.label}`}>
              {result ? plainFailure(result) : ""} Detail: {failedCheck.detail}
            </Notice>
          )}
          {verification.error ? <Notice kind="error" title="The test could not run">{verification.error}</Notice> : <VerifyChecklist job={verification.job} explain={false} />}
          {result && (
            <dl className="facts">
              {result.tokens_per_second !== null && <div><dt>Speed</dt><dd>{result.tokens_per_second} tokens/s</dd></div>}
              {result.digest && <div><dt>Digest</dt><dd>{shortDigest(result.digest)}</dd></div>}
              {result.ollama_version && <div><dt>Ollama</dt><dd>{result.ollama_version}</dd></div>}
            </dl>
          )}
        </>
      )}
      {problem && <Notice kind="error" title="Could not make this the active model">{problem}</Notice>}
    </StepFrame>
  );
}
