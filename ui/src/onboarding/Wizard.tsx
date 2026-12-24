import { useCallback, useEffect, useState } from "react";
import type { Session } from "../api";
import { modelsApi } from "../models/api";
import { useDownloads, useModelData, useVerification } from "../models/hooks";
import { ChooseModel } from "./ChooseModel";
import { HardwareStep } from "./HardwareStep";
import { clampStep, preselect } from "./plan";
import { PrepareStep } from "./PrepareStep";
import { ReviewerStep } from "./ReviewerStep";
import { SignIn } from "./SignIn";
import { Stepper } from "./Stepper";
import styles from "./Wizard.module.css";

interface Props {
  session: Session | null;
  offline: boolean;
  onSession: (session: Session) => void;
  onFinished: (incidentId: string | null) => void;
}

export function Wizard({ session, offline, onSession, onFinished }: Props) {
  const [step, setStep] = useState(1);
  const [modelName, setModelName] = useState<string | null>(null);
  const [restored, setRestored] = useState(false);
  const data = useModelData(session !== null);
  const reload = data.reload;
  const downloads = useDownloads(
    useCallback(() => void reload(), [reload]),
    modelName,
  );
  const verification = useVerification(reload);

  useEffect(() => {
    if (!session || restored) return;
    void modelsApi
      .setupState()
      .then((state) => {
        const saved = clampStep(state.step);
        setStep(saved === 3 && !state.model_name ? 2 : saved);
        setModelName(state.model_name);
      })
      .catch(() => undefined)
      .finally(() => setRestored(true));
  }, [session, restored]);

  const chosen = modelName ?? preselect(data.catalogue, data.hardware, offline);
  const go = (next: number) => {
    setStep(next);
    setModelName(chosen);
    if (next === 2) verification.reset();
    void modelsApi.saveSetupState(next, chosen).catch(() => undefined);
  };
  const entry = data.catalogue?.models.find((model) => model.name === modelName);
  const installed = data.installed.some((model) => model.name === modelName);

  return (
    <div className={styles.screen}>
      <header className={styles.top}>
        <span className={styles.brand}>Tracer</span>
        <span className={styles.tag}>First-time setup</span>
      </header>
      <main className={styles.stage}>
        {session && restored && <Stepper current={step} />}
        <div className={styles.card} key={session && restored ? step : 0}>
          {!session && <SignIn offline={offline} onSession={onSession} />}
          {session && restored && step === 1 && (
            <HardwareStep
              hardware={data.hardware}
              catalogue={data.catalogue}
              loading={data.loading}
              problem={data.problem}
              offline={offline}
              onRetry={() => void reload()}
              onNext={() => go(2)}
            />
          )}
          {session && restored && step === 2 && (
            <ChooseModel
              catalogue={data.catalogue}
              hardware={data.hardware}
              loading={data.loading}
              offline={offline}
              selected={chosen}
              onSelect={setModelName}
              onBack={() => go(1)}
              onNext={() => go(3)}
            />
          )}
          {session && restored && step === 3 && modelName && (
            <PrepareStep
              key={modelName}
              name={modelName}
              entry={entry}
              installed={installed}
              offline={offline}
              downloads={downloads}
              verification={verification}
              onBack={() => go(2)}
              onChoose={() => go(2)}
              onActivated={() => go(4)}
            />
          )}
          {session && restored && step === 4 && <ReviewerStep modelName={modelName} onBack={() => go(3)} onFinished={onFinished} />}
        </div>
      </main>
    </div>
  );
}
