import * as Menu from "@radix-ui/react-dropdown-menu";
import { AlertCircle, Check, ChevronDown, CircleArrowUp, Lock, ScrollText, Settings2 } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { ModelLogo } from "../components/ModelLogo";
import { Spinner } from "../components/Spinner";
import { modelsApi, onModelChange, problemText } from "../models/api";
import { familyOf, formatBytes, shortDigest } from "../models/format";
import { serviceOf } from "../models/services";
import type { ActiveState, InstalledModel } from "../models/types";
import styles from "./ModelChip.module.css";

function same<T>(next: T) {
  return (current: T | null): T => (JSON.stringify(current) === JSON.stringify(next) && current ? current : next);
}

function detail(model: InstalledModel): string {
  const verification = model.verification;
  if (!verification) return "Not tested yet";
  if (!verification.passed) return "Did not pass the test";
  return verification.tokens_per_second ? `Tested · ${verification.tokens_per_second} tok/s` : "Tested";
}

export function ModelChip({ admin, route }: { admin: boolean; route: string }) {
  const [state, setState] = useState<ActiveState | null>(null);
  const [models, setModels] = useState<InstalledModel[] | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const load = useCallback(() => {
    void modelsApi
      .active()
      .then((next) => setState(same(next)))
      .catch(() => undefined);
    if (admin)
      void modelsApi
        .installed()
        .then((list) => {
          setModels(same(list));
          setProblem(null);
        })
        .catch((error: unknown) => setProblem(problemText(error, "The model list is not available.")));
  }, [admin]);
  useEffect(() => {
    load();
    const timer = setInterval(load, 30000);
    const stop = onModelChange(load);
    return () => {
      clearInterval(timer);
      stop();
    };
  }, [load, route]);
  const opened = (open: boolean) => {
    if (open) load();
  };
  const choose = async (name: string) => {
    if (name === state?.active?.name && !serviceOf(state.active.provider)) return;
    setBusy(name);
    setProblem(null);
    try {
      await modelsApi.activate(name);
      setState(await modelsApi.active());
      setModels((list) => list?.map((m) => ({ ...m, active: m.name === name })) ?? null);
    } catch (error) {
      setProblem(problemText(error));
    } finally {
      setBusy(null);
    }
  };
  if (!state) return null;
  const active = state.active;
  const service = serviceOf(active?.provider);
  const held = models?.filter((m) => m.loaded) ?? [];
  const eject = async () => {
    setProblem(null);
    try {
      for (const model of held) await modelsApi.eject(model.name);
      load();
    } catch (error) {
      setProblem(problemText(error));
    }
  };
  const rulesOnly = !active && Boolean(state.rules_only);
  const label = active
    ? `Active model ${active.name}${state.locked ? ", locked for evaluation" : ""}`
    : rulesOnly
      ? "Rules only"
      : "No active model";
  return (
    <Menu.Root onOpenChange={opened}>
      <Menu.Trigger className={`${styles.trigger} ${active || rulesOnly ? "" : styles.warn}`} aria-label={`${label}. Choose model`}>
        {active && <ModelLogo family={familyOf(active.name, active.family)} vendor={service?.vendor} size={18} />}
        {!active && (rulesOnly ? <ScrollText size={16} aria-hidden="true" /> : <AlertCircle size={16} aria-hidden="true" />)}
        <span className={styles.name}>{active ? active.name : rulesOnly ? "Rules only" : "No model"}</span>
        {state.locked && !rulesOnly && <Lock size={12} aria-hidden="true" className={styles.faint} />}
        <ChevronDown size={14} aria-hidden="true" className={styles.chevron} />
      </Menu.Trigger>
      <Menu.Portal>
        <Menu.Content key={models === null ? "loading" : "ready"} className={styles.menu} sideOffset={8} align="end">
          <Menu.Label className={styles.heading}>Model</Menu.Label>
          {active && (!admin || service) && (
            <div className={styles.row} data-current="true">
              <ModelLogo family={familyOf(active.name, active.family)} vendor={service?.vendor} size={20} />
              <span className={styles.text}>
                <span className={styles.title}>{active.name}</span>
                <span className={styles.sub}>
                  {service ? `Online, ${service.label}` : shortDigest(active.digest)}
                  {active.tokens_per_second ? ` · ${active.tokens_per_second} tok/s` : ""}
                </span>
              </span>
              <Check size={15} aria-hidden="true" className={styles.check} />
            </div>
          )}
          {!active && (
            <p className={styles.note}>
              {rulesOnly
                ? "The model is switched off by configuration. Rules produce every result."
                : "No model is active, so results use rules only and are marked degraded."}
            </p>
          )}
          {admin && models === null && !problem && (
            <div className={styles.loading}>
              <Spinner size={14} label="Loading models" />
            </div>
          )}
          {admin && models && (
            <Menu.RadioGroup value={service ? "" : (active?.name ?? "")} onValueChange={(name) => void choose(name)}>
              {models.map((model) => {
                const usable = Boolean(model.verification?.passed) && !state.locked;
                return (
                  <Menu.RadioItem
                    key={model.name}
                    value={model.name}
                    disabled={!usable || busy !== null}
                    className={styles.row}
                    onSelect={(event) => event.preventDefault()}
                  >
                    <ModelLogo family={familyOf(model.name, model.family)} size={20} />
                    <span className={styles.text}>
                      <span className={styles.title}>{model.name}</span>
                      <span className={styles.sub}>{detail(model)}</span>
                    </span>
                    {busy === model.name ? (
                      <Spinner size={14} />
                    ) : (
                      <Menu.ItemIndicator>
                        <Check size={15} aria-hidden="true" className={styles.check} />
                      </Menu.ItemIndicator>
                    )}
                  </Menu.RadioItem>
                );
              })}
              {models.length === 0 && !service && <p className={styles.note}>No model is installed.</p>}
            </Menu.RadioGroup>
          )}
          {problem && (
            <p className={styles.problem} role="alert">
              {problem}
            </p>
          )}
          {state.locked && (
            <p className={styles.note}>
              <Lock size={12} aria-hidden="true" /> Locked for evaluation
            </p>
          )}
          {!admin && !state.locked && <p className={styles.note}>Only an administrator can change the model.</p>}
          {admin && (
            <>
              <Menu.Separator className={styles.separator} />
              {held.length > 0 && !state.locked && (
                <Menu.Item className={styles.row} onSelect={() => void eject()}>
                  <CircleArrowUp size={16} aria-hidden="true" className={styles.faint} />
                  <span className={styles.text}>
                    <span className={styles.title}>Eject from memory</span>
                    <span className={styles.sub}>Frees {formatBytes(held.reduce((sum, m) => sum + (m.loaded?.size_bytes ?? 0), 0))}</span>
                  </span>
                </Menu.Item>
              )}
              <Menu.Item className={styles.row} onSelect={() => (window.location.hash = "#/models")}>
                <Settings2 size={16} aria-hidden="true" className={styles.faint} />
                <span className={styles.title}>Manage models</span>
              </Menu.Item>
            </>
          )}
        </Menu.Content>
      </Menu.Portal>
    </Menu.Root>
  );
}
