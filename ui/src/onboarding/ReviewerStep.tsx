import { CheckCircle2, PlayCircle } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Button } from "../components/Button";
import { Notice } from "../components/Notice";
import { modelsApi, problemText } from "../models/api";
import { StepFrame } from "./StepFrame";
import styles from "./Steps.module.css";

const USERNAME = /^[a-z0-9][a-z0-9._-]{2,39}$/;

interface Props {
  modelName: string | null;
  onBack: () => void;
  onFinished: (incidentId: string | null) => void;
}

export function ReviewerStep({ modelName, onBack, onFinished }: Props) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");
  const [reviewer, setReviewer] = useState<string | null>(null);
  const [skipped, setSkipped] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState<"create" | "sample" | "plain" | null>(null);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!USERNAME.test(username)) return setError("Use 3 to 40 lowercase letters, digits, dots, dashes or underscores.");
    if (password.length < 10) return setError("The password needs at least 10 characters.");
    if (password !== again) return setError("The two passwords do not match.");
    setBusy("create");
    setError("");
    try {
      await modelsApi.createReviewer(username, password);
      setReviewer(username);
    } catch (problem) {
      setError(problemText(problem));
    } finally {
      setBusy(null);
    }
  };
  const finish = async (withSample: boolean) => {
    setBusy(withSample ? "sample" : "plain");
    setError("");
    try {
      await modelsApi.completeSetup();
      onFinished(withSample ? (await modelsApi.runSample()).incident_id : null);
    } catch (problem) {
      setError(problemText(problem));
      setBusy(null);
    }
  };
  if (reviewer || skipped) {
    return (
      <StepFrame
        title="Setup is complete"
        subtitle="Run the sample incident to watch an investigation from alert to approval package."
        onBack={() => {
          setReviewer(null);
          setSkipped(false);
        }}
        next={{ label: "Run the sample incident", onClick: () => void finish(true), busy: busy === "sample" }}
        aside={<Button variant="ghost" onClick={() => void finish(false)} busy={busy === "plain"} disabled={busy !== null}>Go to Tracer</Button>}
      >
        <div className={styles.doneCard}>
          <CheckCircle2 size={28} aria-hidden="true" />
          <dl>
            <div><dt>Active model</dt><dd>{modelName ?? "none"}</dd></div>
            <div><dt>Reviewer</dt><dd>{reviewer ?? "not created yet"}</dd></div>
          </dl>
        </div>
        {skipped && <Notice kind="info" title="No reviewer yet">An administrator can add reviewers later. Until then nobody can approve a diagnosis.</Notice>}
        {error && <Notice kind="error" title="Could not finish setup">{error}</Notice>}
        <p className={styles.quiet}><PlayCircle size={15} aria-hidden="true" /> The sample is a recorded incident; nothing outside this machine is contacted.</p>
      </StepFrame>
    );
  }
  return (
    <StepFrame
      title="Create the first reviewer"
      subtitle="Reviewers read each diagnosis and approve or reject it. The administrator account manages models and cannot review."
      onBack={onBack}
      aside={<Button variant="ghost" onClick={() => setSkipped(true)}>Skip for now</Button>}
    >
      <form className={styles.form} onSubmit={(event) => void submit(event)} noValidate>
        <label>
          Reviewer username
          <input value={username} onChange={(event) => setUsername(event.target.value.toLowerCase())} autoComplete="off" required aria-describedby="username-rule" />
        </label>
        <small id="username-rule" className={styles.rule}>3 to 40 lowercase letters, digits, dots, dashes or underscores.</small>
        <label>
          Password
          <input type="password" value={password} onChange={(event) => setPassword(event.target.value)} autoComplete="new-password" required aria-describedby="password-rule" />
        </label>
        <small id="password-rule" className={styles.rule}>At least 10 characters.</small>
        <label>
          Repeat the password
          <input type="password" value={again} onChange={(event) => setAgain(event.target.value)} autoComplete="new-password" required />
        </label>
        {error && <p className={styles.error} role="alert">{error}</p>}
        <Button type="submit" variant="primary" busy={busy === "create"}>Create reviewer</Button>
      </form>
    </StepFrame>
  );
}
