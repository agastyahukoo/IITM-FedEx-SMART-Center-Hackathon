import * as Dialog from "@radix-ui/react-dialog";
import { Power, X } from "lucide-react";
import { Button } from "../components/Button";
import { shortDigest } from "./format";
import type { VerificationControl } from "./hooks";
import { VerifyChecklist } from "./VerifyChecklist";
import styles from "./Dialog.module.css";

interface Props {
  name: string | null;
  display: string;
  control: VerificationControl;
  canActivate: boolean;
  onActivate: (name: string) => void;
  onClose: () => void;
}

export function VerifyDialog({ name, display, control, canActivate, onActivate, onClose }: Props) {
  const result = control.job?.state === "done" ? control.job.result : undefined;
  return (
    <Dialog.Root open={name !== null} onOpenChange={(open) => !open && onClose()}>
      <Dialog.Portal>
        <Dialog.Overlay className={styles.overlay} />
        <Dialog.Content className={styles.content} aria-describedby="verify-description">
          <Dialog.Title className={styles.title}>Testing {display}</Dialog.Title>
          <Dialog.Description id="verify-description" className={styles.description}>
            Tracer checks that the model answers, returns the structured format it needs, and that its exact version can be recorded.
          </Dialog.Description>
          {control.error ? (
            <p role="alert" className={styles.description}>{control.error}</p>
          ) : (
            <VerifyChecklist job={control.job} />
          )}
          {result && (
            <dl className={styles.facts}>
              <div>
                <dt>Speed</dt>
                <dd>{result.tokens_per_second ? `${result.tokens_per_second} tok/s` : "not measured"}</dd>
              </div>
              <div>
                <dt>Digest</dt>
                <dd>{result.digest ? shortDigest(result.digest) : "none"}</dd>
              </div>
              <div>
                <dt>Ollama</dt>
                <dd>{result.ollama_version ?? "unknown"}</dd>
              </div>
            </dl>
          )}
          <div className={styles.footer}>
            {name && result?.passed && canActivate && (
              <Button variant="primary" icon={<Power size={16} aria-hidden="true" />} onClick={() => onActivate(name)}>
                Set active
              </Button>
            )}
            {name && result && !result.passed && (
              <Button variant="secondary" onClick={() => void control.run(name)}>Try again</Button>
            )}
            <Dialog.Close asChild>
              <Button variant="secondary">Close</Button>
            </Dialog.Close>
          </div>
          <Dialog.Close asChild>
            <Button variant="ghost" className={styles.close} aria-label="Close" icon={<X size={18} aria-hidden="true" />} />
          </Dialog.Close>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
