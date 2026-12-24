import * as AlertDialog from "@radix-ui/react-alert-dialog";
import { Trash2 } from "lucide-react";
import { Button } from "../components/Button";
import { formatBytes } from "./format";
import styles from "./Dialog.module.css";

interface Props {
  target: { name: string; display: string; size: string } | null;
  busy: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}

export function DeleteDialog({ target, busy, onConfirm, onCancel }: Props) {
  return (
    <AlertDialog.Root open={target !== null} onOpenChange={(open) => !open && onCancel()}>
      <AlertDialog.Portal>
        <AlertDialog.Overlay className={styles.overlay} />
        <AlertDialog.Content className={styles.content}>
          <AlertDialog.Title className={styles.title}>Delete {target?.display}?</AlertDialog.Title>
          <AlertDialog.Description className={styles.description}>
            This frees {target?.size ?? formatBytes(0)} on disk. You can download it again later. Runs that already used this model keep their record.
          </AlertDialog.Description>
          <div className={styles.footer}>
            <AlertDialog.Cancel asChild>
              <Button variant="secondary">Keep it</Button>
            </AlertDialog.Cancel>
            <Button variant="danger" busy={busy} icon={<Trash2 size={16} aria-hidden="true" />} onClick={onConfirm}>
              Delete model
            </Button>
          </div>
        </AlertDialog.Content>
      </AlertDialog.Portal>
    </AlertDialog.Root>
  );
}
