import { CheckCircle2, CircleDashed, Download as DownloadIcon, FlaskConical, Gauge, Power, ShieldAlert, Trash2, X } from "lucide-react";
import { Badge } from "../components/Badge";
import { Button } from "../components/Button";
import { FitBadge } from "../components/FitBadge";
import { ModelLogo } from "../components/ModelLogo";
import { ProgressBar } from "../components/ProgressBar";
import { formatBytes, formatEta, formatSpeed, primaryAction } from "./format";
import type { Download } from "./types";
import type { CardModel } from "./view";
import styles from "./ModelCard.module.css";

interface Props {
  model: CardModel;
  download: Download | null;
  readOnly: boolean;
  downloadBlocked: string | null;
  busy: boolean;
  onDownload: (model: CardModel) => void;
  onCancel: () => void;
  onTest: (model: CardModel) => void;
  onActivate: (model: CardModel) => void;
  onDelete: (model: CardModel) => void;
  selected?: boolean;
}

export function ModelCard({ model, download, readOnly, downloadBlocked, busy, onDownload, onCancel, onTest, onActivate, onDelete, selected }: Props) {
  const downloading = download !== null && ["queued", "downloading", "verifying"].includes(download.state);
  const action = primaryAction(
    { installed: model.installed, verified: model.verified, active: model.active, downloading, fits: model.fit?.verdict !== "wont_fit" },
    downloadBlocked === null,
  );
  const failed = download?.state === "failed" ? download.error : null;
  return (
    <article className={`${styles.card} ${selected ? styles.selected : ""} ${model.active ? styles.active : ""}`} aria-label={model.display}>
      <header className={styles.head}>
        <ModelLogo family={model.family} />
        <div className={styles.title}>
          <h3>{model.display}</h3>
          <span>{model.subtitle}</span>
        </div>
        {model.fit && <FitBadge verdict={model.fit.verdict} />}
      </header>
      {model.badge && <p className={styles.ribbon}>{model.badge}</p>}
      {model.note && <p className={styles.note}>{model.note}</p>}
      <dl className={styles.meta}>
        <div>
          <dt>Download</dt>
          <dd>{model.size}</dd>
        </div>
        <div>
          <dt>Licence</dt>
          <dd>
            {model.licence ? (
              model.licenceUrl ? (
                <a href={model.licenceUrl} target="_blank" rel="noreferrer">
                  {model.licence}
                </a>
              ) : (
                model.licence
              )
            ) : (
              "Check the model page"
            )}
          </dd>
        </div>
      </dl>
      <div className={styles.badges}>
        {model.active && <Badge tone="blue" icon={<Power size={13} aria-hidden="true" />}>Active</Badge>}
        {model.installed && model.verified && (
          <Badge tone="green" icon={<CheckCircle2 size={13} aria-hidden="true" />}>
            Verified{model.speed ? ` · ${model.speed} tok/s` : ""}
          </Badge>
        )}
        {model.installed && model.tested && !model.verified && (
          <Badge tone="red" icon={<ShieldAlert size={13} aria-hidden="true" />}>Failed verification</Badge>
        )}
        {model.installed && !model.tested && (
          <Badge icon={<CircleDashed size={13} aria-hidden="true" />}>Not tested yet</Badge>
        )}
        {model.unverifiedSource && (
          <Badge tone="amber" icon={<ShieldAlert size={13} aria-hidden="true" />}>Not verified by Tracer</Badge>
        )}
      </div>
      {downloading && download && (
        <div className={styles.progress} aria-live="polite">
          <ProgressBar percent={download.percent} label={`Downloading ${model.display}`} />
          <div className={styles.progressText}>
            <span>
              {download.total_bytes ? `${formatBytes(download.completed_bytes)} of ${formatBytes(download.total_bytes)}` : download.phase}
            </span>
            <span>{formatSpeed(download.speed_bps)} · {formatEta(download.eta_s)}</span>
          </div>
        </div>
      )}
      {failed && <p className={styles.error} role="alert">{failed}</p>}
      {!readOnly && (
        <footer className={styles.actions}>
          {action === "download" && (
            <Button variant="primary" icon={<DownloadIcon size={16} aria-hidden="true" />} onClick={() => onDownload(model)} busy={busy}>
              Download
            </Button>
          )}
          {action === "unavailable" && !model.installed && (
            <Button variant="secondary" disabled icon={<DownloadIcon size={16} aria-hidden="true" />} title={downloadBlocked ?? "This model does not fit on this machine."}>
              {downloadBlocked ? "Downloads off" : "Won't fit"}
            </Button>
          )}
          {action === "downloading" && (
            <Button variant="secondary" icon={<X size={16} aria-hidden="true" />} onClick={onCancel}>
              Cancel download
            </Button>
          )}
          {action === "test" && (
            <Button variant="primary" icon={<FlaskConical size={16} aria-hidden="true" />} onClick={() => onTest(model)}>
              Test model
            </Button>
          )}
          {action === "activate" && (
            <Button variant="primary" icon={<Power size={16} aria-hidden="true" />} onClick={() => onActivate(model)} busy={busy}>
              Set active
            </Button>
          )}
          {model.installed && action !== "test" && !downloading && (
            <Button variant="secondary" icon={<Gauge size={16} aria-hidden="true" />} onClick={() => onTest(model)}>
              {model.tested ? "Test again" : "Test"}
            </Button>
          )}
          {model.installed && !model.active && !downloading && (
            <Button variant="danger" icon={<Trash2 size={16} aria-hidden="true" />} onClick={() => onDelete(model)} aria-label={`Delete ${model.display}`}>
              Delete
            </Button>
          )}
        </footer>
      )}
    </article>
  );
}
