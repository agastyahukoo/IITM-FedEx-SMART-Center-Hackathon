import { MessageSquare, Plus, Send, Trash2, Users, Webhook } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { Button } from "../components/Button";
import { Notice } from "../components/Notice";
import { Spinner } from "../components/Spinner";
import { modelsApi, problemText } from "../models/api";
import { Command } from "../models/Command";
import type { Channel, ChannelKind } from "../models/types";
import { moment } from "../review/text";
import styles from "./Settings.module.css";

const KINDS: Record<ChannelKind, { label: string; icon: typeof Send; hint: string }> = {
  slack: { label: "Slack", icon: MessageSquare, hint: "https://hooks.slack.com/services/…" },
  teams: { label: "Microsoft Teams", icon: Users, hint: "The address of a Workflows webhook" },
  webhook: { label: "Webhook", icon: Webhook, hint: "https://tickets.example.com/hook" },
};

const SAID: Record<string, string> = { sent: "Last message arrived", waiting: "Sending", failed: "Last message failed" };

function stateOf({ last }: Channel): string {
  if (!last) return "Nothing sent yet";
  return `${SAID[last.status] ?? last.status}, ${moment(last.at)} UTC${last.problem ? `: ${last.problem}` : ""}`;
}

export function Notifications() {
  const [channels, setChannels] = useState<Channel[] | null>(null);
  const [kind, setKind] = useState<ChannelKind>("slack");
  const [address, setAddress] = useState("");
  const [label, setLabel] = useState("");
  const [detail, setDetail] = useState(false);
  const [all, setAll] = useState(false);
  const [secret, setSecret] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  useEffect(() => {
    const load = () =>
      modelsApi
        .channels()
        .then((found) => setChannels(found.channels))
        .catch((error: unknown) => setProblem(problemText(error, "The notifications could not be loaded.")));
    void load();
    const timer = window.setInterval(() => void load(), 5000);
    return () => window.clearInterval(timer);
  }, []);
  const doing = async (work: () => Promise<{ channels: Channel[] }>) => {
    setBusy(true);
    setProblem("");
    try {
      const done = await work();
      setChannels(done.channels);
      return done;
    } catch (error) {
      setProblem(problemText(error));
      return null;
    } finally {
      setBusy(false);
    }
  };
  const add = async (event: FormEvent) => {
    event.preventDefault();
    const done = await doing(() => modelsApi.addChannel({ kind, address: address.trim(), label: label.trim(), when: all ? "all" : "incidents", detail, allow_domain: true }));
    if (!done) return;
    setSecret((done as { signing_secret?: string | null }).signing_secret ?? "");
    setAddress("");
    setLabel("");
  };
  return (
    <section aria-labelledby="notify-title">
      <h2 id="notify-title">For your team</h2>
      <p className="muted">Tell Slack, Teams or another system when a report is ready. A webhook can open a ticket in Jira, ServiceNow or any other system.</p>
      {problem && <Notice kind="error" title="That did not work">{problem}</Notice>}
      {!channels && !problem && <Spinner label="Loading notifications" />}
      {channels && channels.length > 0 && (
        <ul className={styles.connections} aria-label="Notification channels">
          {channels.map((c) => {
            const Icon = KINDS[c.kind].icon;
            return (
              <li key={c.channel_id}>
                <span className={styles.icon}>
                  <Icon size={17} aria-hidden="true" />
                </span>
                <div>
                  <h3>{c.label || KINDS[c.kind].label}</h3>
                  <p>{[c.when_to_send === "all" ? "Every report" : "Incidents", c.with_detail ? "with the cause" : "link only", c.project_scope].filter(Boolean).join(" · ")}</p>
                  <p className={c.last?.status === "failed" ? "amber" : "faint"}>{stateOf(c)}</p>
                </div>
                <div className="actions">
                  <Button size="sm" variant="ghost" busy={busy} icon={<Send size={14} aria-hidden="true" />} onClick={() => void doing(() => modelsApi.testChannel(c.channel_id))}>
                    Test
                  </Button>
                  <button type="button" className="icon-btn" aria-label={`Remove ${c.label || KINDS[c.kind].label}`} onClick={() => void doing(() => modelsApi.removeChannel(c.channel_id))}>
                    <Trash2 size={15} aria-hidden="true" />
                  </button>
                </div>
              </li>
            );
          })}
        </ul>
      )}
      {secret && (
        <Notice title="Check each message with this secret" below={<Command text={secret} />}>
          It is shown once. Every message carries a signature made with it.
        </Notice>
      )}
      <form className={styles.form} onSubmit={(event) => void add(event)}>
        <h3>Add a channel</h3>
        <div className="segment" role="group" aria-label="Kind">
          {(Object.keys(KINDS) as ChannelKind[]).map((k) => (
            <button key={k} type="button" aria-pressed={kind === k} onClick={() => setKind(k)}>
              {KINDS[k].label}
            </button>
          ))}
        </div>
        <label className="field">
          Webhook address
          <input type="url" value={address} onChange={(event) => setAddress(event.target.value)} placeholder={KINDS[kind].hint} autoComplete="off" spellCheck={false} required />
        </label>
        <label className="field">
          Name
          <input value={label} onChange={(event) => setLabel(event.target.value)} placeholder="Optional, for example Data on-call" maxLength={60} />
        </label>
        <label className={styles.check}>
          <input type="checkbox" checked={detail} onChange={(event) => setDetail(event.target.checked)} />
          Include the failing component and the cause, not only a link
        </label>
        <label className={styles.check}>
          <input type="checkbox" checked={all} onChange={(event) => setAll(event.target.checked)} />
          Also when it was a false alarm or has recovered
        </label>
        <p className="faint">The address is stored encrypted, and its domain is added to the allowed domains.</p>
        <Button type="submit" variant="primary" busy={busy} disabled={!address.trim()} icon={<Plus size={15} aria-hidden="true" />}>
          Add
        </Button>
      </form>
    </section>
  );
}
