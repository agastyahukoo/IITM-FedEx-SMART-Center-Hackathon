import * as Dialog from "@radix-ui/react-dialog";
import { MessageSquareWarning } from "lucide-react";
import { useState } from "react";
import { ApiError, call, type Project } from "../api";

const ago = (iso: string | null) => (iso ? new Date(iso).toISOString().slice(11, 16) + " UTC" : "");

export function Watching({ projects }: { projects: Project[] }) {
  const watched = projects.filter((p) => p.monitored);
  if (!watched.length) return null;
  return (
    <p data-testid="watching">
      Watching{" "}
      {watched.map((p) => `${p.project} (${p.note ?? "not checked yet"}, last check ${ago(p.checked_at)})`).join(", ")}
    </p>
  );
}

export function Report({ projects, open }: { projects: Project[]; open: (incident: string) => void }) {
  const [project, setProject] = useState("");
  const [words, setWords] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  if (!projects.length) return null;
  const chosen = project || projects[0]!.project;
  const send = async () => {
    setBusy(true);
    setError("");
    try {
      const body = JSON.stringify({ project: chosen, text: words.trim() });
      open((await call<{ incident_id: string }>("/reports", { method: "POST", body })).incident_id);
    } catch (e) {
      setBusy(false);
      setError(
        e instanceof ApiError && e.status === 403
          ? "Your account may not start an investigation."
          : "The report could not be sent. Try again.",
      );
    }
  };
  return (
    <Dialog.Root>
      <Dialog.Trigger asChild>
        <button className="btn primary">
          <MessageSquareWarning size={16} aria-hidden="true" />
          Report a problem
        </button>
      </Dialog.Trigger>
      <Dialog.Portal>
        <Dialog.Overlay className="veil" />
        <Dialog.Content className="modal">
          <Dialog.Title>Report a problem</Dialog.Title>
          <Dialog.Description>
            Say what you see in your own words. Your report starts the search and is not treated as evidence.
          </Dialog.Description>
          <label className="field">
            Project
            <select value={chosen} onChange={(e) => setProject(e.target.value)}>
              {projects.map((p) => (
                <option key={p.project}>{p.project}</option>
              ))}
            </select>
          </label>
          <label className="field">
            What is wrong?
            <textarea
              rows={4}
              maxLength={2000}
              value={words}
              onChange={(e) => setWords(e.target.value)}
              placeholder="The delivery dashboard still shows yesterday's numbers"
            />
          </label>
          {error && (
            <p role="alert" className="callout">
              {error}
            </p>
          )}
          <div className="actions">
            <Dialog.Close className="btn ghost" disabled={busy}>Cancel</Dialog.Close>
            <button className="btn primary" disabled={busy || words.trim().length < 8} onClick={() => void send()}>
              {busy ? "Starting…" : "Start investigation"}
            </button>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
