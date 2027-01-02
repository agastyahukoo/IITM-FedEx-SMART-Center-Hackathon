import { Check, Download, X } from "lucide-react";
import { Button } from "../components/Button";
import { Spinner } from "../components/Spinner";
import { sameTarget, type Work } from "./flow";
import { isRunning } from "./format";
import type { Download as Job } from "./types";
import type { CardModel } from "./view";
import styles from "./GetButton.module.css";

export interface Getting {
  locked: boolean;
  /** Why nothing can be downloaded now, or null. */
  blocked: string | null;
  download: Job | null;
  work: Work | null;
  onBlocked?: (model: CardModel) => void;
  onGet: (model: CardModel) => void;
  onCancel: () => void;
  onUse: (model: CardModel) => void;
}

/** One button from the shelf to daily use: Get, the download, the test, Use, In use. */
export function GetButton({ model, large = false, prominent = large, locked, blocked, download, work, onBlocked, onGet, onCancel, onUse }: Getting & { model: CardModel; large?: boolean; prominent?: boolean }) {
  const size = large ? "md" : "sm";
  const job = download?.name === model.name && isRunning(download) ? download : null;
  const mine = sameTarget(work, { name: model.name });
  if (model.active)
    return (
      <span className={styles.used}>
        <Check size={15} aria-hidden="true" /> In use
      </span>
    );
  if (job)
    return (
      <span className={styles.going}>
        <span role="progressbar" aria-label={`Downloading ${model.display}`} aria-valuenow={Math.round(job.percent)} aria-valuemin={0} aria-valuemax={100} style={{ "--done": `${job.percent}%` } as React.CSSProperties}>
          {job.total_bytes ? `${Math.round(job.percent)}%` : "Starting"}
        </span>
        <button type="button" className="icon-btn" aria-label={`Stop downloading ${model.display}`} onClick={onCancel}>
          <X size={15} aria-hidden="true" />
        </button>
      </span>
    );
  if (mine && work?.phase !== "failed")
    return (
      <span className={styles.testing} role="status">
        <Spinner size={14} /> {work?.phase === "switching" ? "Switching" : "Testing"}
      </span>
    );
  if (locked) return null;
  if (model.installed)
    return (
      <Button size={size} variant="primary" aria-label={`Use ${model.display}`} disabled={work !== null && work.phase !== "failed"} onClick={() => onUse(model)}>
        {mine || (model.tested && !model.verified) ? "Test again" : "Use"}
      </Button>
    );
  if (model.fit?.verdict === "wont_fit") return <span className={styles.no}>Too large</span>;
  const explain = blocked && onBlocked && !large ? onBlocked : null;
  return (
    <Button
      size={size}
      variant={prominent ? "primary" : "secondary"}
      icon={<Download size={15} aria-hidden="true" />}
      aria-label={`Get ${model.display}`}
      disabled={(Boolean(blocked) && !explain) || isRunning(download)}
      title={blocked ?? undefined}
      onClick={() => (explain ?? onGet)(model)}
    >
      Get
    </Button>
  );
}
