import { ScanLine } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { Button } from "../components/Button";
import { ApiError, call, setCsrf, type LoginInfo, type Session } from "../api";
import styles from "./Login.module.css";

export function signInProblem(error: unknown): string {
  if (error instanceof ApiError && error.status === 429) {
    return "Too many failed attempts. Wait a few minutes, then try again.";
  }
  return "That username and password did not match.";
}

export function Login({ onDone, notice }: { onDone: (session: Session) => void; notice?: string }) {
  const [hint, setHint] = useState<string | null>(null);
  useEffect(() => {
    void call<LoginInfo>("/auth/login")
      .then((info) => setHint(info.demo_hint))
      .catch(() => undefined);
  }, []);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const session = await call<Session>("/auth/login", {
        method: "POST",
        body: JSON.stringify({ username, password }),
      });
      setCsrf(session.csrf_token);
      onDone(session);
    } catch (problem) {
      setError(signInProblem(problem));
      setBusy(false);
    }
  };
  return (
    <main className={styles.screen}>
      <form className={styles.card} onSubmit={(event) => void submit(event)}>
        <h1>
          <ScanLine size={28} />
          Tracer
        </h1>
        <p>Sign in to investigate incidents and review recommendations.</p>
        {notice && (
          <p className={styles.notice} role="status">
            {notice}
          </p>
        )}
        <label>
          Username
          <input
            value={username}
            onChange={(event) => setUsername(event.target.value)}
            autoComplete="username"
            required
          />
        </label>
        <label>
          Password
          <input
            type="password"
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            autoComplete="current-password"
            required
          />
        </label>
        {error && (
          <p className={styles.error} role="alert">
            {error}
          </p>
        )}
        <Button type="submit" variant="primary" busy={busy}>
          Sign in
        </Button>
        {hint && <p className={styles.hint}>{hint}</p>}
      </form>
    </main>
  );
}
