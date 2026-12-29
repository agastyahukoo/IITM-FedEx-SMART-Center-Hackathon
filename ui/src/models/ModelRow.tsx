import { CheckCircle2, ChevronRight, CircleDashed, Download as DownloadIcon, FlaskConical, Power, ShieldAlert, X } from "lucide-react";
import { Badge } from "../components/Badge";
import { Button } from "../components/Button";
import { FitBadge } from "../components/FitBadge";
import { ModelLogo } from "../components/ModelLogo";
import { ProgressBar } from "../components/ProgressBar";
import { formatBytes, formatEta, formatSpeed, isRunning, primaryAction } from "./format";
import type { Download } from "./types";
import type { CardModel } from "./view";
import styles from "./ModelRow.module.css";

export interface RowActions {
  readOnly: boolean;
  downloadBlocked: string | null;
  needsEngine?: boolean;
  busyName: string | null;
  download: Download | null;
  onDownload: (model: CardModel) => void;
  onCancel: () => void;
  onTest: (model: CardModel) => void;
  onActivate: (model: CardModel) => void;
}

function State({ model }: { model: CardModel }) {
  if (model.installed && model.verified)
    return (
      <span className="fit gpu">
        <CheckCircle2 size={14} aria-hidden="true" />
        Verified{model.speed ? ` · ${model.speed} tok/s` : ""}
      </span>
    );
  if (model.installed && model.tested)
    return (
      <span className="fit wont_fit">
        <ShieldAlert size={14} aria-hidden="true" />
        Failed the test
      </span>
    );
  if (model.installed)
    return (
      <span className="fit">
        <CircleDashed size={14} aria-hidden="true" />
        Not tested yet
      </span>
    );
  return model.fit ? <FitBadge verdict={model.fit.verdict} /> : null;
}

export function ModelRow({ model, selected, onSelect, ...actions }: RowActions & { model: CardModel; selected?: boolean; onSelect?: () => void }) {
  const { readOnly, downloadBlocked, busyName } = actions;
  const download = actions.download?.name === model.name ? actions.download : null;
  const downloading = isRunning(download);
  const action = primaryAction(
    { installed: model.installed, verified: model.verified, active: model.active, downloading, fits: model.fit?.verdict !== "wont_fit" },
    downloadBlocked === null,
  );
  const failed = download?.state === "failed" ? download.error : null;
  return (
    <article className={`${styles.row} ${selected ? styles.selected : ""}`} aria-label={model.display}>
      <ModelLogo family={model.family} size={36} />
      <div className={styles.title}>
        {onSelect ? (
          <button type="button" aria-pressed={selected} onClick={onSelect}>
            <h3>{model.display}</h3>
          </button>
        ) : (
          <h3>{model.display}</h3>
        )}
        <span>
          {[model.subtitle, model.size].filter(Boolean).join(" · ")}
        </span>
      </div>
      <div className={styles.marks}>
        {model.active && <Badge tone="green">Active</Badge>}
        {model.badge && <Badge tone={model.badge.startsWith("Best") ? "blue" : "neutral"}>{model.badge}</Badge>}
        {model.unverifiedSource && (
          <Badge tone="amber" icon={<ShieldAlert size={13} aria-hidden="true" />}>Not verified by Tracer</Badge>
        )}
        <State model={model} />
      </div>
      {!readOnly && action !== "active" && (
        <div className={styles.action}>
          {action === "download" && (
            <Button size="sm" variant={selected ? "primary" : "secondary"} icon={<DownloadIcon size={15} aria-hidden="true" />} onClick={() => actions.onDownload(model)}>
              Download
            </Button>
          )}
          {action === "unavailable" && (
            <Button size="sm" disabled title={downloadBlocked ?? "This model does not fit on this machine."}>
              {actions.needsEngine ? "Needs Ollama" : downloadBlocked ? "Downloads off" : "Won't fit"}
            </Button>
          )}
          {action === "downloading" && (
            <Button size="sm" icon={<X size={15} aria-hidden="true" />} onClick={actions.onCancel}>
              Cancel download
            </Button>
          )}
          {action === "test" && (
            <Button size="sm" variant={selected ? "primary" : "secondary"} icon={<FlaskConical size={15} aria-hidden="true" />} onClick={() => actions.onTest(model)}>
              Test model
            </Button>
          )}
          {action === "activate" && (
            <Button size="sm" variant={selected ? "primary" : "secondary"} icon={<Power size={15} aria-hidden="true" />} onClick={() => actions.onActivate(model)} busy={busyName === model.name}>
              Set active
            </Button>
          )}
        </div>
      )}
      {onSelect && <ChevronRight size={16} aria-hidden="true" className={styles.arrow} />}
      {downloading && download && (
        <div className={styles.progress} aria-live="polite">
          <ProgressBar percent={download.percent} label={`Downloading ${model.display}`} />
          <span>
            {download.total_bytes ? `${formatBytes(download.completed_bytes)} of ${formatBytes(download.total_bytes)}` : download.phase}
          </span>
          <span>
            {formatSpeed(download.speed_bps)} · {formatEta(download.eta_s)}
          </span>
        </div>
      )}
      {failed && (
        <p className={`callout ${styles.wide}`} role="alert">
          {failed}
        </p>
      )}
    </article>
  );
}
