import { ExternalLink, Gauge as TestIcon, Trash2 } from "lucide-react";
import { Button } from "../components/Button";
import { FitBadge } from "../components/FitBadge";
import { Gauge } from "../components/Gauge";
import { ModelLogo } from "../components/ModelLogo";
import { formatGigabytes } from "./format";
import type { Hardware } from "./types";
import type { CardModel } from "./view";
import styles from "./ModelDetails.module.css";

interface Props {
  model: CardModel;
  hardware: Hardware | null;
  readOnly: boolean;
  onTest: (model: CardModel) => void;
  onDelete: (model: CardModel) => void;
}

export function ModelDetails({ model, hardware, readOnly, onTest, onDelete }: Props) {
  const gpu = hardware?.gpus[0];
  const onGpu = gpu && model.fit?.verdict === "gpu";
  const free = onGpu ? gpu.vram_free_mb / 1024 : (hardware?.ram_free_gb ?? 0);
  return (
    <aside className={styles.panel} aria-label={`About ${model.display}`}>
      <header>
        <ModelLogo family={model.family} size={44} />
        <div>
          <h2>{model.display}</h2>
          <code>{model.name}</code>
        </div>
      </header>
      {model.note && <p className="muted">{model.note}</p>}
      {model.fit && hardware && (
        <div className={styles.fit}>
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
      <dl>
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
      {!readOnly && model.installed && (
        <footer className="actions">
          {model.tested && (
            <Button size="sm" icon={<TestIcon size={15} aria-hidden="true" />} onClick={() => onTest(model)}>
              Test again
            </Button>
          )}
          {!model.active && (
            <Button size="sm" variant="danger" icon={<Trash2 size={15} aria-hidden="true" />} onClick={() => onDelete(model)} aria-label={`Delete ${model.display}`}>
              Delete
            </Button>
          )}
        </footer>
      )}
    </aside>
  );
}
