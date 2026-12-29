import * as Dialog from "@radix-ui/react-dialog";
import { X } from "lucide-react";
import { useEffect, useState } from "react";
import type { ReplayCase } from "./library";
import { live } from "./live";
import { textOf } from "./transport";

export const SHOW = "tracer:replay-file";

export function Replay({ cases }: { cases: ReplayCase[] }) {
  const [file, setFile] = useState<{ title: string; text: string } | null>(null);
  const [online, setOnline] = useState(false);
  useEffect(() => {
    const listen = (event: Event) => setFile(textOf(cases, (event as CustomEvent<string>).detail));
    window.addEventListener(SHOW, listen);
    void live.configured().then(setOnline);
    return () => window.removeEventListener(SHOW, listen);
  }, [cases]);
  return (
    <>
      <aside className="replay" aria-label="Offline replay">
        <strong>Offline replay</strong>
        <span>Recorded synthetic investigations. Nothing is sent, run or approved here.</span>
        {online && <button onClick={() => void live.open()}>Open live Tracer</button>}
      </aside>
      <Dialog.Root open={!!file} onOpenChange={(open) => !open && setFile(null)}>
        <Dialog.Portal>
          <Dialog.Overlay className="veil" />
          <Dialog.Content className="modal drawer inspector" aria-describedby={undefined}>
            <header>
              <Dialog.Title>{file?.title}</Dialog.Title>
              <Dialog.Close className="icon-btn" aria-label="Close file">
                <X size={17} aria-hidden="true" />
              </Dialog.Close>
            </header>
            <pre>{file?.text}</pre>
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>
    </>
  );
}
