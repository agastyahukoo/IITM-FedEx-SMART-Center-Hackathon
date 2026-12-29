import * as Dialog from "@radix-ui/react-dialog";
import { Power } from "lucide-react";
import { Button } from "../components/Button";
import { shortDigest } from "./format";
import type { VerificationControl } from "./hooks";
import { serviceOf } from "./services";
import { VerifyChecklist } from "./VerifyChecklist";
import { useReturnFocus } from "../components/useReturnFocus";

interface Props {
  name: string | null;
  display: string;
  provider?: string;
  control: VerificationControl;
  canActivate: boolean;
  onActivate: (name: string) => void;
  onClose: () => void;
}

export function VerifyDialog({ name, display, provider, control, canActivate, onActivate, onClose }: Props) {
  const focus = useReturnFocus();
  const result = control.job?.state === "done" ? control.job.result : undefined;
  return (
    <Dialog.Root open={name !== null} onOpenChange={(open) => !open && onClose()}>
      <Dialog.Portal>
        <Dialog.Overlay className="veil" />
        <Dialog.Content {...focus} className="modal" aria-describedby="verify-description">
          <Dialog.Title>Testing {display}</Dialog.Title>
          <Dialog.Description id="verify-description">
            {provider
              ? `Tracer asks one short question with invented data and checks the structured format it needs. ${serviceOf(provider)?.company ?? "The service"} bills a very small amount.`
              : "Tracer checks that the model answers, returns the structured format it needs, and that its exact version can be recorded."}
          </Dialog.Description>
          {control.error ? (
            <p role="alert" className="callout">{control.error}</p>
          ) : (
            <VerifyChecklist job={control.job} />
          )}
          {result && (
            <dl className="facts">
              <div>
                <dt>Speed</dt>
                <dd>{result.tokens_per_second ? `${result.tokens_per_second} tok/s` : "not measured"}</dd>
              </div>
              {provider ? (
                <div>
                  <dt>Service</dt>
                  <dd>{serviceOf(provider)?.host}</dd>
                </div>
              ) : (
                <>
                  <div>
                    <dt>Version</dt>
                    <dd>{result.digest ? shortDigest(result.digest) : "none"}</dd>
                  </div>
                  <div>
                    <dt>Ollama</dt>
                    <dd>{result.ollama_version ?? "unknown"}</dd>
                  </div>
                </>
              )}
            </dl>
          )}
          <div className="actions">
            {name && result?.passed && canActivate && (
              <Button variant="primary" icon={<Power size={16} aria-hidden="true" />} onClick={() => onActivate(name)}>
                Set active
              </Button>
            )}
            {name && result && !result.passed && (
              <Button variant="secondary" onClick={() => void control.run(name, provider)}>Try again</Button>
            )}
            <Dialog.Close asChild>
              <Button variant="secondary">Close</Button>
            </Dialog.Close>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
