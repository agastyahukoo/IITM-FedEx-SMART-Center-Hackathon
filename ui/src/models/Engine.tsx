import { Download, Play, RefreshCw } from "lucide-react";
import { useState } from "react";
import { Button } from "../components/Button";
import { modelsApi, problemText } from "./api";
import type { EngineState, ServiceStatus } from "./types";

export const engineState = (status: ServiceStatus | null): EngineState | null =>
  status && (status.ollama_state ?? (status.ollama_reachable ? "running" : "stopped"));

export function EngineActions({ status, onChange, primary = false }: { status: ServiceStatus; onChange: () => void; primary?: boolean }) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const state = engineState(status);
  const start = async () => {
    setBusy(true);
    setProblem("");
    try {
      await modelsApi.startEngine();
      onChange();
    } catch (error) {
      setProblem(problemText(error, "Ollama could not be started."));
    } finally {
      setBusy(false);
    }
  };
  if (state === "running") return null;
  return (
    <div className="actions">
      {status.can_start_ollama && (
        <Button size="sm" variant={primary ? "primary" : "secondary"} busy={busy || state === "starting"} icon={<Play size={14} aria-hidden="true" />} onClick={() => void start()}>
          Start Ollama
        </Button>
      )}
      {state === "missing" && status.install_page && (
        <a className={`btn small ${primary ? "primary" : ""}`} href={status.install_page} target="_blank" rel="noreferrer">
          <Download size={14} aria-hidden="true" />
          Get Ollama
        </a>
      )}
      {!status.can_start_ollama && (
        <Button size="sm" variant="ghost" icon={<RefreshCw size={14} aria-hidden="true" />} onClick={onChange}>
          Check again
        </Button>
      )}
      {problem && <span role="alert" className="amber">{problem}</span>}
    </div>
  );
}
