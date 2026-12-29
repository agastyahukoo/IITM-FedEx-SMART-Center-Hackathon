import { Globe, Lock, PlayCircle } from "lucide-react";
import { Badge } from "../components/Badge";
import { Button } from "../components/Button";
import { ModelLogo } from "../components/ModelLogo";
import { familyOf, formatDate } from "./format";
import { serviceOf } from "./services";
import type { ActiveState } from "./types";
import styles from "./ActiveCard.module.css";

interface Props {
  state: ActiveState | null;
  onRunSample?: () => void;
  runningSample?: boolean;
}

export function ActiveCard({ state, onRunSample, runningSample }: Props) {
  const active = state?.active ?? null;
  const service = serviceOf(active?.provider);
  if (!active)
    return (
      <section className={styles.card} aria-label="Active model">
        <div className={styles.main}>
          <h2>No active model</h2>
          <p>Tracer finds causes with fixed rules until you test a model and set it active.</p>
        </div>
      </section>
    );
  const facts = [
    service ? service.host : "On this computer",
    active.tokens_per_second ? `${active.tokens_per_second} tok/s` : null,
    active.verified_at ? `Tested ${formatDate(active.verified_at)}` : null,
  ].filter(Boolean);
  return (
    <section className={styles.card} aria-label="Active model">
      <ModelLogo family={familyOf(active.name, active.family)} vendor={service?.vendor} size={42} />
      <div className={styles.main}>
        <h2>
          {active.name}
          <Badge tone="green">Active</Badge>
          {service && <Badge tone="amber" icon={<Globe size={12} aria-hidden="true" />}>Online</Badge>}
          {state?.locked && <Badge icon={<Lock size={12} aria-hidden="true" />}>Locked for evaluation</Badge>}
        </h2>
        <p>{facts.join(" · ")}</p>
        {service && <p>Masked evidence of new investigations is sent to {service.host}.</p>}
      </div>
      {onRunSample && (
        <Button icon={<PlayCircle size={16} aria-hidden="true" />} onClick={onRunSample} busy={runningSample}>
          Run a sample
        </Button>
      )}
    </section>
  );
}
