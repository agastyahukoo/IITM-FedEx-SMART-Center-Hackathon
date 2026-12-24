import { Cpu, Lock, PlayCircle, Sparkles } from "lucide-react";
import { Badge } from "../components/Badge";
import { Button } from "../components/Button";
import { ModelLogo } from "../components/ModelLogo";
import { familyOf, formatDate, shortDigest } from "./format";
import type { ActiveState } from "./types";
import styles from "./ActiveCard.module.css";

interface Props {
  state: ActiveState | null;
  onRunSample?: () => void;
  runningSample?: boolean;
}

export function ActiveCard({ state, onRunSample, runningSample }: Props) {
  const active = state?.active ?? null;
  const locked = state?.locked ?? false;
  if (!active) {
    return (
      <section className={`${styles.card} ${styles.empty}`} aria-label="Active model">
        <Sparkles size={26} aria-hidden="true" />
        <div>
          <h2>No active model yet</h2>
          <p>Pick a model below, test it, and set it active. Until then Tracer runs without a model and marks every result as degraded.</p>
        </div>
      </section>
    );
  }
  return (
    <section className={styles.card} aria-label="Active model">
      <ModelLogo family={familyOf(active.name, active.family)} size={56} />
      <div className={styles.main}>
        <div className={styles.line}>
          <span className={styles.label}>Active model</span>
          {locked && <Badge tone="neutral" icon={<Lock size={13} aria-hidden="true" />}>Locked for evaluation</Badge>}
        </div>
        <h2>{active.name}</h2>
        <dl className={styles.facts}>
          <div>
            <dt>Digest</dt>
            <dd title={active.digest}>{shortDigest(active.digest)}</dd>
          </div>
          <div>
            <dt>Speed</dt>
            <dd>{active.tokens_per_second ? `${active.tokens_per_second} tok/s` : "not measured"}</dd>
          </div>
          <div>
            <dt>Verified</dt>
            <dd>{formatDate(active.verified_at)}</dd>
          </div>
          <div>
            <dt>Licence</dt>
            <dd>{active.licence ?? "see model page"}</dd>
          </div>
          {active.ollama_version && (
            <div>
              <dt>Ollama</dt>
              <dd><Cpu size={13} aria-hidden="true" /> {active.ollama_version}</dd>
            </div>
          )}
        </dl>
      </div>
      {onRunSample && (
        <Button variant="secondary" icon={<PlayCircle size={16} aria-hidden="true" />} onClick={onRunSample} busy={runningSample}>
          Run the sample incident
        </Button>
      )}
    </section>
  );
}
