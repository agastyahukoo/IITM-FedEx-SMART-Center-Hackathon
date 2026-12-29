import { useState, type FormEvent } from "react";
import { Button } from "../components/Button";
import { Notice } from "../components/Notice";
import { call, setCsrf, type Session } from "../api";
import { problemText } from "../models/api";
import styles from "./Settings.module.css";

const MIN_LENGTH = 10;

export function DefaultPasswordBanner({ session }: { session: Session }) {
  const others = (session.default_accounts ?? []).filter((name) => name !== session.username);
  if (!session.default_password && others.length === 0) return null;
  const who = [...(session.default_password ? ["your account"] : []), ...others.map((name) => `"${name}"`)].join(" and ");
  return (
    <div className={styles.banner}>
      <Notice kind="warning" title="Default password in use" action={<a href="#/account">Change it</a>}>
        {who.charAt(0).toUpperCase() + who.slice(1)} still {session.default_password && others.length === 0 ? "uses" : "use"} the
        default password. Anyone who knows it can sign in.
      </Notice>
    </div>
  );
}

function PasswordFields({ id, password, again, onPassword, onAgain }: { id: string; password: string; again: string; onPassword: (value: string) => void; onAgain: (value: string) => void }) {
  return (
    <>
      <label className="field">
        New password
        <input type="password" value={password} onChange={(event) => onPassword(event.target.value)} autoComplete="new-password" required aria-describedby={`${id}-rule`} />
      </label>
      <small id={`${id}-rule`} className={styles.rule}>At least {MIN_LENGTH} characters, not the default, and not containing the username.</small>
      <label className="field">
        Repeat the new password
        <input type="password" value={again} onChange={(event) => onAgain(event.target.value)} autoComplete="new-password" required />
      </label>
    </>
  );
}

function localProblem(password: string, again: string): string {
  if (password.length < MIN_LENGTH) return `Use at least ${MIN_LENGTH} characters.`;
  if (password !== again) return "The two new passwords do not match.";
  return "";
}

function ResetForm({ username, onDone }: { username: string; onDone: () => void }) {
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const problem = localProblem(password, again);
    if (problem) return setError(problem);
    setBusy(true);
    setError("");
    try {
      await call(`/admin/accounts/${encodeURIComponent(username)}/password`, { method: "POST", body: JSON.stringify({ new_password: password }) });
      onDone();
    } catch (failure) {
      setError(problemText(failure));
      setBusy(false);
    }
  };
  return (
    <form className={styles.form} onSubmit={(event) => void submit(event)} noValidate aria-labelledby={`reset-${username}`}>
      <h2 id={`reset-${username}`}>Set a new password for "{username}"</h2>
      <PasswordFields id={`reset-${username}`} password={password} again={again} onPassword={setPassword} onAgain={setAgain} />
      {error && <p className="callout" role="alert">{error}</p>}
      <Button type="submit" busy={busy}>Set password</Button>
    </form>
  );
}

export function Account({ session, onSession }: { session: Session; onSession: (session: Session) => void }) {
  const [current, setCurrent] = useState("");
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");
  const [error, setError] = useState("");
  const [done, setDone] = useState("");
  const [busy, setBusy] = useState(false);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const problem = localProblem(password, again);
    if (problem) return setError(problem);
    setBusy(true);
    setError("");
    try {
      const next = await call<Session>("/auth/password", { method: "POST", body: JSON.stringify({ current_password: current, new_password: password }) });
      setCsrf(next.csrf_token);
      onSession(next);
      setDone("Your password was changed. Other sessions for this account were signed out.");
      setCurrent("");
      setPassword("");
      setAgain("");
    } catch (failure) {
      setError(problemText(failure));
    } finally {
      setBusy(false);
    }
  };
  const others = (session.default_accounts ?? []).filter((name) => name !== session.username);
  return (
    <div className={styles.stack}>
      <h2>Account</h2>
      <p className="muted">Signed in as <strong>{session.username}</strong> ({session.role}). Sessions end after {session.idle_minutes ?? 30} minutes without activity.</p>
      {done && <Notice kind="info" title="Password changed">{done}</Notice>}
      {session.federated ? (
        <p className="muted">Your organisation's identity provider manages this account and its password.</p>
      ) : (
        <form className={styles.form} onSubmit={(event) => void submit(event)} noValidate aria-labelledby="change-title">
          <h2 id="change-title">Change your password</h2>
          <label className="field">
            Current password
            <input type="password" value={current} onChange={(event) => setCurrent(event.target.value)} autoComplete="current-password" required />
          </label>
          <PasswordFields id="own" password={password} again={again} onPassword={setPassword} onAgain={setAgain} />
          {error && <p className="callout" role="alert">{error}</p>}
          <Button type="submit" variant="primary" busy={busy}>Change password</Button>
        </form>
      )}
      {session.role === "admin" &&
        others.map((name) => (
          <ResetForm
            key={name}
            username={name}
            onDone={() => {
              onSession({ ...session, default_accounts: (session.default_accounts ?? []).filter((item) => item !== name) });
              setDone(`A new password was set for "${name}". Their open sessions were signed out.`);
            }}
          />
        ))}
    </div>
  );
}
