import { useCallback, useEffect, useRef, useState } from "react";
import { modelsApi, problemText } from "./api";
import type { VerificationJob } from "./types";
import { plainFailure } from "./verifyText";

const ASK_MS = 700;

export interface Target {
  name: string;
  display: string;
  provider?: string;
}

export interface Work {
  target: Target;
  phase: "testing" | "switching" | "failed";
  job: VerificationJob | null;
  problem: string | null;
}

export interface Flow {
  work: Work | null;
  /** Test a model that has not passed yet, then make it the one Tracer uses. */
  use: (target: Target, tested: boolean) => Promise<void>;
  /** Test a model and leave the choice to the person. */
  prepare: (target: Target) => Promise<void>;
  clear: () => void;
}

export const sameTarget = (work: Work | null, target: { name: string; provider?: string }) =>
  work !== null && work.target.name === target.name && (work.target.provider ?? "") === (target.provider ?? "");

const wait = (ms: number) => new Promise((resolve) => window.setTimeout(resolve, ms));

export function useFlow(onUsed: (target: Target) => void, onChange: () => void): Flow {
  const [work, setWork] = useState<Work | null>(null);
  const turn = useRef(0);
  const heard = useRef({ onUsed, onChange });
  heard.current = { onUsed, onChange };
  useEffect(
    () => () => {
      turn.current += 1;
    },
    [],
  );
  const test = useCallback(async (target: Target, mine: number): Promise<boolean> => {
    setWork({ target, phase: "testing", job: null, problem: null });
    let job = await modelsApi.startVerification(target.name, target.provider);
    while (job.state === "running") {
      if (mine !== turn.current) return false;
      setWork({ target, phase: "testing", job, problem: null });
      await wait(ASK_MS);
      job = await modelsApi.verification(job.verification_id);
    }
    if (mine !== turn.current) return false;
    heard.current.onChange();
    if (job.state === "done" && job.result?.passed) return true;
    setWork({ target, phase: "failed", job, problem: job.result ? plainFailure(job.result) : (job.error ?? "The test could not be completed.") });
    return false;
  }, []);
  const run = useCallback(
    async (target: Target, tested: boolean, activate: boolean) => {
      const mine = ++turn.current;
      try {
        if (!tested && !(await test(target, mine))) return;
        if (activate) {
          setWork({ target, phase: "switching", job: null, problem: null });
          await modelsApi.activate(target.name, target.provider);
        }
        if (mine !== turn.current) return;
        setWork(null);
        heard.current.onChange();
        if (activate) heard.current.onUsed(target);
      } catch (error) {
        if (mine === turn.current) setWork({ target, phase: "failed", job: null, problem: problemText(error) });
      }
    },
    [test],
  );
  const use = useCallback((target: Target, tested: boolean) => run(target, tested, true), [run]);
  const prepare = useCallback((target: Target) => run(target, false, false), [run]);
  const clear = useCallback(() => {
    turn.current += 1;
    setWork(null);
  }, []);
  return { work, use, prepare, clear };
}
