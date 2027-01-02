import type { Session } from "../api";
import { Page } from "../shell/Page";
import { About } from "./About";
import { Account } from "./Account";
import { Appearance } from "./Appearance";
import { Desktop } from "./Desktop";
import { Network } from "./Network";
import { Notifications } from "./Notifications";
import { SetupDemo } from "./SetupDemo";
import { Tools } from "./Tools";
import styles from "./Settings.module.css";

const PANES = [
  { route: "/account", label: "Account", admin: false },
  { route: "/account/appearance", label: "Appearance", admin: false },
  { route: "/account/tools", label: "Connected tools", admin: false },
  { route: "/account/network", label: "Network", admin: true },
  { route: "/account/notifications", label: "Notifications", admin: false },
  { route: "/account/setup", label: "Setup demo", admin: true },
  { route: "/account/about", label: "About", admin: false },
] as const;

export function Settings({ session, route, onSession }: { session: Session; route: string; onSession: (session: Session) => void }) {
  const panes = PANES.filter((pane) => !pane.admin || session.role === "admin");
  const pane = panes.find((p) => p.route === route) ?? panes[0]!;
  return (
    <Page title="Settings">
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
          {pane.label === "Connected tools" && <Tools />}
          {pane.label === "Network" && <Network />}
          {pane.label === "Notifications" && <Desktop />}
          {pane.label === "Notifications" && session.role === "admin" && <Notifications />}
          {pane.label === "Setup demo" && <SetupDemo />}
          {pane.label === "About" && <About />}
        </div>
      </div>
    </Page>
  );
}
