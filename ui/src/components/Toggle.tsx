import * as Switch from "@radix-ui/react-switch";
import styles from "./Toggle.module.css";

export function Toggle({ id, checked, onChange, label, disabled }: { id?: string; checked: boolean; onChange: (checked: boolean) => void; label?: string; disabled?: boolean }) {
  return (
    <Switch.Root id={id} className={styles.switch} checked={checked} onCheckedChange={onChange} aria-label={label} disabled={disabled}>
      <Switch.Thumb className={styles.thumb} />
    </Switch.Root>
  );
}
