import { HardDrive, ShieldCheck, UserCheck } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Button } from "../components/Button";
import { Notice } from "../components/Notice";
import { call, setCsrf, type Session } from "../api";
import { signInProblem } from "../shell/Login";
import { StepFrame } from "./StepFrame";
import styles from "./Steps.module.css";

const POINTS = [
  { icon: ShieldCheck, title: "Read-only", text: "Tracer reads logs, runs and history. It cannot change, restart or delete anything." },
  { icon: HardDrive, title: "Runs on this machine", text: "The model runs here. Incident data is not sent to an outside service." },
  { icon: UserCheck, title: "A person decides", text: "Every diagnosis waits for a reviewer to approve or reject it." },
];

interface Props {
  offline: boolean;
  onSession: (session: Session) => void;
}

export function SignIn({ offline, onSession }: Props) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const next = await call<Session>("/auth/login", { method: "POST", body: JSON.stringify({ username, password }) });
      setCsrf(next.csrf_token);
      onSession(next);
    } catch (problem) {
      setError(signInProblem(problem));
      setBusy(false);
    }
  };
  return (
    <StepFrame title="Welcome to Tracer" subtitle="Sign in as the administrator to set up this machine. Setup has four steps and takes about ten minutes, most of it the model download.">
      <div className={styles.split}>
        <ul className={styles.points}>
          {POINTS.map(({ icon: Icon, title, text }) => (
            <li key={title}>
              <span className={styles.pointIcon}><Icon size={20} aria-hidden="true" /></span>
              <div>
                <strong>{title}</strong>
                <p>{text}</p>
              </div>
            </li>
          ))}
        </ul>
        <form className={styles.form} onSubmit={(event) => void submit(event)}>
          <h2>Administrator sign-in</h2>
          <label>
            Username
            <input value={username} onChange={(event) => setUsername(event.target.value)} autoComplete="username" required />
          </label>
          <label>
            Password
            <input type="password" value={password} onChange={(event) => setPassword(event.target.value)} autoComplete="current-password" required />
          </label>
          {error && <p className={styles.error} role="alert">{error}</p>}
          <Button type="submit" variant="primary" busy={busy}>Sign in</Button>
        </form>
      </div>
      {offline && <Notice kind="offline" title="Offline mode">Downloads are off, so only models already on this machine can be used.</Notice>}
    </StepFrame>
  );
}
