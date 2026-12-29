import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import { call, setCsrf, type LoginInfo, type Session } from "../api";
import { Button } from "../components/Button";
import { About } from "./About";
import styles from "./Login.module.css";
import { signInProblem } from "./signInText";
import { SsoLink } from "./SsoLink";

interface Props {
  title: string;
  text: string;
  notice?: ReactNode;
  onDone: (session: Session) => void;
  children?: ReactNode;
}

export function SignInForm({ title, text, notice, onDone, children }: Props) {
  const [info, setInfo] = useState<LoginInfo | null>(null);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    void call<LoginInfo>("/auth/login")
      .then(setInfo)
      .catch(() => undefined);
  }, []);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const session = await call<Session>("/auth/login", { method: "POST", body: JSON.stringify({ username, password }) });
      setCsrf(session.csrf_token);
      onDone(session);
    } catch (problem) {
      setError(signInProblem(problem));
      setBusy(false);
    }
  };
  return (
    <div className={styles.screen}>
      <About />
      <main className={styles.side}>
        <form className={styles.card} onSubmit={(event) => void submit(event)}>
          <h1>{title}</h1>
          <p>{text}</p>
          {notice}
          {info?.sso_label && <SsoLink label={info.sso_label} divided={info.mode === "both"} />}
          {info?.mode !== "sso" && (
            <>
              <label className="field">
                Username
                <input value={username} onChange={(event) => setUsername(event.target.value)} autoComplete="username" required />
              </label>
              <label className="field">
                Password
                <input type="password" value={password} onChange={(event) => setPassword(event.target.value)} autoComplete="current-password" required />
              </label>
              {error && (
                <p className="callout" role="alert">
                  {error}
                </p>
              )}
              <Button type="submit" variant="primary" busy={busy}>
                Sign in
              </Button>
            </>
          )}
          {info?.demo_hint && <p className={styles.hint}>{info.demo_hint}</p>}
          {children}
        </form>
      </main>
    </div>
  );
}
