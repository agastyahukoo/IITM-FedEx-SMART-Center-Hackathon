import { useState, type FormEvent } from "react";
import { call, setCsrf, type Session } from "../api";
import { Button } from "../components/Button";
import { problemText } from "../models/api";
import styles from "../shell/Login.module.css";
import { accountProblem } from "./account";
import { SetupWindow } from "./SetupWindow";

export function FirstAccount({ token, onDone }: { token: string | null; onDone: (session: Session) => void }) {
  const [username, setUsername] = useState("admin");
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const problem = accountProblem(username, password, again);
    if (problem) return setError(problem);
    setBusy(true);
    setError("");
    try {
      const session = await call<Session>("/setup/account", { method: "POST", body: JSON.stringify({ token, username, password }) });
      setCsrf(session.csrf_token);
      onDone(session);
    } catch (failure) {
      setError(problemText(failure));
      setBusy(false);
    }
  };
  return (
    <SetupWindow stage="Account">
      <div className={styles.side}>
        <form className={styles.card} onSubmit={(event) => void submit(event)} noValidate>
          <h1>Welcome to Tracer</h1>
          {token ? (
            <>
              <p>It finds why a data pipeline failed, with the evidence. It only reads, and a person decides. First, create the administrator account.</p>
              <label className="field">
                Username
                <input value={username} onChange={(event) => setUsername(event.target.value.toLowerCase())} autoComplete="username" required />
              </label>
              <label className="field">
                Password
                <input type="password" value={password} onChange={(event) => setPassword(event.target.value)} autoComplete="new-password" required aria-describedby="first-password-rule" />
              </label>
              <small id="first-password-rule">At least 10 characters, without the username. It can't be recovered, so keep it safe.</small>
              <label className="field">
                Repeat the password
                <input type="password" value={again} onChange={(event) => setAgain(event.target.value)} autoComplete="new-password" required />
              </label>
              {error && (
                <p className="callout" role="alert">
                  {error}
                </p>
              )}
              <Button type="submit" variant="primary" busy={busy}>
                Create account
              </Button>
            </>
          ) : (
            <p>No account exists yet. Open Tracer from its own window to create the first one.</p>
          )}
        </form>
      </div>
    </SetupWindow>
  );
}
