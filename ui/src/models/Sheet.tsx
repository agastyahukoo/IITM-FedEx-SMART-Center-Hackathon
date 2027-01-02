import * as Dialog from "@radix-ui/react-dialog";
import { X } from "lucide-react";
import type { ReactNode } from "react";
import { useReturnFocus } from "../components/useReturnFocus";
import styles from "./Sheet.module.css";

/** A panel at the side for one model or service, so the store behind it stays in place. */
export function Sheet({ open, logo, title, note, onClose, children }: { open: boolean; logo: ReactNode; title: string; note: string; onClose: () => void; children: ReactNode }) {
  const focus = useReturnFocus();
  return (
    <Dialog.Root open={open} onOpenChange={(next) => !next && onClose()}>
      <Dialog.Portal>
        <Dialog.Overlay className="veil" />
        <Dialog.Content {...focus} className={styles.sheet}>
          <header>
            {logo}
            <div>
              <Dialog.Title>{title}</Dialog.Title>
              <Dialog.Description>{note}</Dialog.Description>
            </div>
            <Dialog.Close className="icon-btn" aria-label="Close">
              <X size={17} aria-hidden="true" />
            </Dialog.Close>
          </header>
          <div className={styles.body}>{children}</div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
