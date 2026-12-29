import type { Session } from "../api";
import { Account } from "./Account";
import { Appearance } from "./Appearance";
import { Connections } from "./Connections";
import styles from "./Settings.module.css";

const PANES = [
  { route: "/account", label: "Account" },
  { route: "/account/appearance", label: "Appearance" },
  { route: "/account/connections", label: "Connections" },
] as const;

export function Settings({ session, route, onSession }: { session: Session; route: string; onSession: (session: Session) => void }) {
  const panes = PANES.filter((pane) => pane.label !== "Connections" || session.role === "admin");
  const pane = panes.find((p) => p.route === route) ?? panes[0]!;
  return (
    <div className="page">
      <div className="page-head">
        <h1>Settings</h1>
      </div>
      <div className={styles.split}>
        <nav aria-label="Settings">
          {panes.map((p) => (
            <a key={p.route} href={`#${p.route}`} aria-current={p === pane ? "page" : undefined}>
              {p.label}
            </a>
          ))}
        </nav>
        <div className={styles.pane}>
          {pane.label === "Account" && <Account session={session} onSession={onSession} />}
          {pane.label === "Appearance" && <Appearance />}
          {pane.label === "Connections" && <Connections />}
        </div>
      </div>
    </div>
  );
}
