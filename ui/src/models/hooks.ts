import { useCallback, useEffect, useRef, useState } from "react";
import { rehearsing } from "../api";
import { modelsApi, problemText } from "./api";
import { notice } from "../window/notices";
import { isRunning } from "./format";
import type {
  ActiveState,
  Catalogue,
  Download,
  Hardware,
  InstalledModel,
  ServiceStatus,
  VerificationJob,
} from "./types";

export interface ModelData {
  active: ActiveState | null;
  installed: InstalledModel[];
  catalogue: Catalogue | null;
  hardware: Hardware | null;
  status: ServiceStatus | null;
  loading: boolean;
  problem: string | null;
  reload: () => Promise<void>;
}

const PATIENCE_MS = 30000;
const MEMORY_MS = 6000;
const REHEARSAL_MS = 120;

export function useModelData(enabled = true): ModelData {
  const [active, setActive] = useState<ActiveState | null>(null);
  const [installed, setInstalled] = useState<InstalledModel[]>([]);
  const [catalogue, setCatalogue] = useState<Catalogue | null>(null);
  const [hardware, setHardware] = useState<Hardware | null>(null);
  const [status, setStatus] = useState<ServiceStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [problem, setProblem] = useState<string | null>(null);
  const [missed, setMissed] = useState(0);
  const began = useRef(Date.now());
  const reload = useCallback(async () => {
    if (!enabled) return;
    const [a, s, i, c, h] = await Promise.allSettled([
      modelsApi.active(),
      modelsApi.status(),
      modelsApi.installed(),
      modelsApi.catalogue(),
      modelsApi.hardware(),
    ]);
    if (a.status === "fulfilled") setActive(a.value);
    if (s.status === "fulfilled") setStatus(s.value);
    if (i.status === "fulfilled") setInstalled(i.value);
    if (c.status === "fulfilled") setCatalogue(c.value);
    if (h.status === "fulfilled") setHardware(h.value);
    if (s.status === "rejected") {
      setMissed((n) => n + 1);
      if (Date.now() - began.current < PATIENCE_MS) return;
      setProblem("The model service is not reachable.");
    } else if (i.status === "rejected" && s.value.ollama_reachable) setProblem(problemText(i.reason));
    else setProblem(null);
    setLoading(false);
  }, [enabled]);
  useEffect(() => {
    void reload();
  }, [reload]);
  useEffect(() => {
    if (!missed || status) return;
    const timer = setTimeout(() => void reload(), Date.now() - began.current < PATIENCE_MS ? 1000 : 4000);
    return () => clearTimeout(timer);
  }, [missed, status, reload]);
  // A model is loaded and let go by itself, so the memory it holds is looked at again while the page is open.
  const runs = Boolean(status?.ollama_reachable);
  useEffect(() => {
    if (!enabled || !runs) return;
    const timer = setInterval(() => {
      if (document.visibilityState === "visible") void modelsApi.installed().then(setInstalled).catch(() => undefined);
    }, MEMORY_MS);
    return () => clearInterval(timer);
  }, [enabled, runs]);
  const waiting = status !== null && !status.ollama_reachable;
  useEffect(() => {
    if (!waiting) return;
    const timer = setInterval(() => {
      void modelsApi
        .status()
        .then((next) => {
          setStatus(next);
          if (next.ollama_reachable) void reload();
        })
        .catch(() => undefined);
    }, 4000);
    return () => clearInterval(timer);
  }, [waiting, reload]);
  return { active, installed, catalogue, hardware, status, loading, problem, reload };
}

export interface DownloadControl {
  download: Download | null;
  ready: boolean;
  error: string | null;
  start: (name: string) => Promise<void>;
  cancel: () => Promise<void>;
  clear: () => void;
}

export function useDownloads(onComplete: (name: string) => void, preferName?: string | null): DownloadControl {
  const [id, setId] = useState<string | null>(null);
  const [download, setDownload] = useState<Download | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [ready, setReady] = useState(false);
  const completed = useRef<string | null>(null);
  const notify = useRef(onComplete);
  notify.current = onComplete;

  useEffect(() => {
    let cancelled = false;
    void modelsApi
      .downloads()
      .then((jobs) => {
        if (cancelled) return;
        const mine = jobs.filter((job) => !preferName || job.name === preferName);
        const current = mine.find((job) => isRunning(job)) ?? mine[mine.length - 1] ?? null;
        if (current) {
          setId(current.download_id);
          setDownload(current);
          if (!isRunning(current)) completed.current = current.download_id;
        }
      })
      .catch(() => undefined)
      .finally(() => {
        if (!cancelled) setReady(true);
      });
    return () => {
      cancelled = true;
    };
  }, [preferName]);

  useEffect(() => {
    if (!id) return;
    const source = rehearsing() ? null : new EventSource(`/api/v1/models/downloads/${id}/events`);
    const accept = (job: Download) => {
      setDownload(job);
      if (!isRunning(job)) {
        stop();
        if (completed.current === job.download_id) return;
        completed.current = job.download_id;
        if (job.state === "failed") notice("downloads", "The download did not finish", job.name, "/models");
        if (job.state === "complete") {
          notice("downloads", "A model has arrived", `${job.name} is on this computer. Tracer tests it next.`, "/models");
          notify.current(job.name);
        }
      }
    };
    const look = () => {
      void modelsApi
        .downloads()
        .then((jobs) => {
          const job = jobs.find((item) => item.download_id === id);
          if (job) accept(job);
        })
        .catch(() => undefined);
    };
    const timer = source ? 0 : window.setInterval(look, REHEARSAL_MS);
    const stop = () => {
      source?.close();
      window.clearInterval(timer);
    };
    if (!source) return stop;
    source.onmessage = (event: MessageEvent<string>) => accept(JSON.parse(event.data) as Download);
    source.onerror = look;
    return stop;
  }, [id]);

  const start = useCallback(async (name: string) => {
    setError(null);
    try {
      const job = await modelsApi.startDownload(name);
      completed.current = null;
      setId(job.download_id);
      setDownload(job);
    } catch (problem) {
      setError(problemText(problem));
    }
  }, []);

  const cancel = useCallback(async () => {
    if (!id) return;
    try {
      setDownload(await modelsApi.cancelDownload(id));
    } catch (problem) {
      setError(problemText(problem));
    }
  }, [id]);

  const clear = useCallback(() => {
    setId(null);
    setDownload(null);
    setError(null);
  }, []);

  return { download, ready, error, start, cancel, clear };
}

export interface VerificationControl {
  job: VerificationJob | null;
  running: boolean;
  error: string | null;
  run: (name: string, provider?: string) => Promise<void>;
  reset: () => void;
}

export function useVerification(onFinished: () => void): VerificationControl {
  const [job, setJob] = useState<VerificationJob | null>(null);
  const [error, setError] = useState<string | null>(null);
  const notify = useRef(onFinished);
  notify.current = onFinished;

  useEffect(() => {
    if (!job || job.state !== "running") return;
    const timer = setInterval(() => {
      void modelsApi
        .verification(job.verification_id)
        .then((next) => {
          setJob(next);
          if (next.state !== "running") notify.current();
        })
        .catch((problem: unknown) => setError(problemText(problem)));
    }, 1000);
    return () => clearInterval(timer);
  }, [job]);

  const run = useCallback(async (name: string, provider?: string) => {
    setError(null);
    setJob(null);
    try {
      setJob(await modelsApi.startVerification(name, provider));
    } catch (problem) {
      setError(problemText(problem));
    }
  }, []);

  const reset = useCallback(() => {
    setJob(null);
    setError(null);
  }, []);

  return { job, running: job?.state === "running", error, run, reset };
}
