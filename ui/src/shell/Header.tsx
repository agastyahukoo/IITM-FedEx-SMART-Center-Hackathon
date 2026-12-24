import { LogOut, ScanLine } from "lucide-react";
import type { Session } from "../api";
import { ModelChip } from "./ModelChip";
import styles from "./Header.module.css";

interface Props {
  session: Session;
  route: string;
  onSignOut: () => void;
}

export function Header({ session, route, onSignOut }: Props) {
  const admin = session.role === "admin";
  return (
    <header className={styles.header}>
      <a className={styles.brand} href="#/">
        <ScanLine size={23} />
        Tracer
      </a>
      <nav aria-label="Main" className={styles.nav}>
        <a href="#/" aria-current={route === "/" || route.startsWith("/incidents") ? "page" : undefined}>
          Incidents
        </a>
        {admin && (
          <a href="#/models" aria-current={route === "/models" ? "page" : undefined}>
            Models
          </a>
        )}
      </nav>
      <div className={styles.right}>
        <ModelChip admin={admin} route={route} />
        <a className={styles.user} href="#/account" aria-current={route === "/account" ? "page" : undefined} aria-label={`Account settings for ${session.username}`}>
          {session.username}
        </a>
        <button type="button" className={styles.signout} onClick={onSignOut} aria-label="Sign out">
          <LogOut size={16} aria-hidden="true" />
        </button>
      </div>
    </header>
  );
}
