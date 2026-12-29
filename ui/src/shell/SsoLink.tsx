import { Building2 } from "lucide-react";
import { startAddress } from "./signInText";
import styles from "./SsoLink.module.css";

export function SsoLink({ label, divided }: { label: string; divided: boolean }) {
  return (
    <div className={styles.sso}>
      <a className="btn" href={startAddress(window.location.hash)}>
        <Building2 size={16} aria-hidden="true" />
        Continue with {label}
      </a>
      {divided && <span className={styles.divider}>or use a local account</span>}
    </div>
  );
}
