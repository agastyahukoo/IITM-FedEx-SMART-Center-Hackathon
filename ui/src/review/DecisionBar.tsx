import * as Dialog from "@radix-ui/react-dialog";
import { Check, Lock, ShieldCheck } from "lucide-react";
import { useState } from "react";
import { ApiError, call, idempotencyKey, type Pack } from "../api";
import { reach } from "../inbox/start";
import { moment, pretty } from "./text";
import { useReturnFocus } from "../components/useReturnFocus";

type Action = "approve" | "reject" | "request_more";

export function Recorded({ review: r }: { review: Pack["review"] }) {
  if (r.decision_state === "awaiting_review") return null;
  return (
    <div className="recorded" role="status">
      <Check size={17} aria-hidden="true" />
      <div>
        <p>
          <strong>{r.outcome ?? pretty(r.decision_state)}</strong> by {r.reviewer_reference}, {moment(r.decided_at)} UTC. No change applied.
        </p>
        {(r.reason || r.question) && <p className="said">{r.reason || r.question}</p>}
        {r.resolution && <p>{r.resolution}</p>}
      </div>
    </div>
  );
}

export function DecisionBar({ pack, reload, canReview }: { pack: Pack; reload: (notice?: string) => void; canReview: boolean }) {
  const focus = useReturnFocus();
  const [action, setAction] = useState<Action | null>(null);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [key, setKey] = useState("");
  const r = pack.review;
  if (r.decision_state !== "awaiting_review") return null;
  if (!canReview)
    return (
      <div className="decide">
        <span>
          <Lock size={15} aria-hidden="true" />
          Read only. A reviewer must record the decision.
        </span>
      </div>
    );
  const proposed = pack.recommendation.status === "proposed_not_applied";
  const approve = r.subject?.approve_label ?? (proposed ? "Approve recommendation" : "Accept assessment");
  const labels = { approve, reject: "Reject", request_more: "Request more evidence" };
  const effect = {
    approve: proposed
      ? "Records that you approve this recommendation. Tracer applies nothing, and the incident is not marked as resolved."
      : "Records that you accept this assessment. No change is proposed, and the incident is not marked as resolved.",
    reject: "Records that you reject it, with your reason. This revision is then closed.",
    request_more: "Starts a new revision that looks for an answer to your question. This revision stays as it is.",
  };
  const ask = { approve: "Note (optional)", reject: "Reason for rejection", request_more: "What should be investigated?" };
  async function confirm() {
    if (busy || !action) return;
    setBusy(true);
    try {
      await call(`/incidents/${pack.identity.incident_id}/packages/${pack.identity.revision}/review`, {
        method: "POST",
        body: JSON.stringify({
          fingerprint: pack.fingerprint,
          expected_revision: pack.identity.revision,
          idempotency_key: key,
          decision: action,
          ...(action === "request_more" ? { question: note.trim() } : { reason: note.trim() || undefined }),
        }),
      });
      reach("decision");
      reload();
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        reload("Your decision was not recorded: this revision was decided or replaced in the meantime. This is its latest state.");
        return;
      }
      const refused = e instanceof ApiError && e.status === 422 ? (e.body as { detail?: unknown } | null)?.detail : null;
      setError(typeof refused === "string" ? `Decision not saved: ${refused}.` : "Decision not saved. Check your session and retry.");
      setBusy(false);
    }
  }
  return (
    <div className="decide" role="group" aria-label="Your decision">
      <span>
        <ShieldCheck size={16} aria-hidden="true" />
        Decision only. No change will be applied.
      </span>
      <div className="actions">
        {(["request_more", "reject", "approve"] as const).map((a) => (
          <button
            key={a}
            className={`btn ${a === "approve" ? "primary" : a === "reject" ? "danger" : ""}`}
            onClick={() => {
              setNote("");
              setAction(a);
              setKey(idempotencyKey());
              setError("");
            }}
          >
            {labels[a]}
          </button>
        ))}
      </div>
      <Dialog.Root
        open={!!action}
        onOpenChange={(flag) => {
          if (!flag && !busy) setAction(null);
        }}
      >
        <Dialog.Portal>
          <Dialog.Overlay className="veil" />
          <Dialog.Content {...focus} className="modal">
            <Dialog.Title>{action && labels[action]}</Dialog.Title>
            <Dialog.Description asChild>
              <div>
                <p className="subject">{r.subject?.text ?? pack.observation.locations.alerting_asset}</p>
                <p>{action && effect[action]}</p>
              </div>
            </Dialog.Description>
            <label className="field">
              {action && ask[action]}
              <textarea rows={3} value={note} maxLength={500} onChange={(e) => setNote(e.target.value)} />
            </label>
            {error && <p role="alert" className="callout">{error}</p>}
            <div className="actions">
              <small className="faint">Revision {pack.identity.revision}</small>
              <Dialog.Close className="btn ghost" disabled={busy}>
                Cancel
              </Dialog.Close>
              <button className="btn primary" disabled={busy || (action !== "approve" && !note.trim())} onClick={() => void confirm()}>
                {busy ? "Recording…" : "Confirm decision"}
              </button>
            </div>
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>
    </div>
  );
}
