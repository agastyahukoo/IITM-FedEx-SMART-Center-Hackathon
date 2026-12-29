import { useCallback, useEffect, useState } from "react";
import type { Session } from "../api";
import { Mark, TeamLogo } from "../components/TeamLogo";
import { Spinner } from "../components/Spinner";
import { modelsApi } from "../models/api";
import { useDownloads, useModelData, useVerification } from "../models/hooks";
import { ChooseModel } from "./ChooseModel";
import { HardwareStep } from "./HardwareStep";
import { clampStep, preselect, STEPS } from "./plan";
import { PrepareStep } from "./PrepareStep";
import { ReviewerStep } from "./ReviewerStep";
import { SignIn } from "./SignIn";
import { Stepper } from "./Stepper";
import styles from "./Wizard.module.css";

const LAST = STEPS.length;

interface Props {
  session: Session | null;
  offline: boolean;
  notice?: string;
  onSession: (session: Session) => void;
  onFinished: (incidentId: string | null) => void;
}

export function Wizard({ session, offline, notice, onSession, onFinished }: Props) {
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

  const withoutModel = () => {
    setStep(LAST);
    setModelName(null);
    void modelsApi.saveSetupState(LAST, null).catch(() => undefined);
  };
  if (!session) return <SignIn offline={offline} notice={notice} onSession={onSession} />;
  if (!restored)
    return (
      <div className="boot">
        <Spinner label="Loading setup" />
      </div>
    );
  return (
    <div className={styles.screen}>
      <aside className={styles.side} data-side="setup">
        <span className={styles.brand} data-drag>
          <Mark size={24} />
          Tracer setup
        </span>
        <Stepper current={step} />
        <footer>
          <span>You can leave at any time. Setup continues where you stopped.</span>
          <TeamLogo height={56} />
        </footer>
      </aside>
      <main className={styles.stage}>
        <div key={step}>
          {step === 1 && (
            <HardwareStep
              hardware={data.hardware}
              catalogue={data.catalogue}
              loading={data.loading}
              problem={data.problem}
              status={data.status}
              offline={offline}
              onRetry={() => void reload()}
              onNext={() => go(2)}
              onRules={withoutModel}
            />
          )}
          {step === 2 && (
            <ChooseModel
              catalogue={data.catalogue}
              hardware={data.hardware}
              loading={data.loading}
              offline={offline}
              selected={chosen}
              onSelect={setModelName}
              onBack={() => go(1)}
              onNext={() => go(3)}
              onRules={withoutModel}
            />
          )}
          {step === 3 && modelName && (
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
              onActivated={() => go(LAST)}
            />
          )}
          {step === LAST && <ReviewerStep modelName={modelName} onBack={() => go(modelName ? 3 : 2)} onFinished={onFinished} />}
        </div>
      </main>
    </div>
  );
}
