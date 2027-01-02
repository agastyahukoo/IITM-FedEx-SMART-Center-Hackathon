import { Lock, PlayCircle } from "lucide-react";
import { Button } from "../components/Button";
import { ModelLogo } from "../components/ModelLogo";
import { familyOf } from "./format";
import { isServer, placeOf, serviceOf } from "./services";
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
        <div>
          <h2>Rules only</h2>
          <p>Tracer finds causes with fixed rules. A model can add leads and reply to questions.</p>
        </div>
      </section>
    );
  const facts = [
    placeOf(active.provider),
    active.tokens_per_second ? `${active.tokens_per_second} tok/s` : null,
    service ? `Masked evidence goes to ${service.host}` : isServer(active.provider) ? null : "Nothing leaves it",
  ].filter(Boolean);
  return (
    <section className={styles.card} aria-label="Active model">
      <ModelLogo family={familyOf(active.name, active.family)} vendor={service?.vendor} size={38} />
      <div>
        <h2>
          {active.name}
          <span className={styles.on}>In use</span>
          {state?.locked && (
            <span>
              <Lock size={12} aria-hidden="true" /> Locked for evaluation
            </span>
          )}
        </h2>
        <p>{facts.join(" · ")}</p>
      </div>
      {onRunSample && (
        <Button variant="ghost" icon={<PlayCircle size={16} aria-hidden="true" />} onClick={onRunSample} busy={runningSample}>
          Try it on a sample
        </Button>
      )}
    </section>
  );
}
