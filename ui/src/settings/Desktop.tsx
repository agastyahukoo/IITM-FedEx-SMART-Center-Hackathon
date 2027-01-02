import { Bell } from "lucide-react";
import { useState } from "react";
import { Button } from "../components/Button";
import { Toggle } from "../components/Toggle";
import { onMac } from "../shell/keys";
import { inOwnWindow } from "../window/host";
import { NOTICES, setNotice, tryNotice, wantsNotice } from "../window/notices";
import styles from "./Settings.module.css";

/** Messages from Windows or macOS itself, for the person at this computer. */
export function Desktop() {
  const [, redraw] = useState(0);
  const system = onMac ? "macOS" : "Windows";
  return (
    <section aria-labelledby="desktop-title">
      <h2 id="desktop-title">On this computer</h2>
      {inOwnWindow() ? (
        <>
          <p className="muted">{system} tells you while Tracer is in the background.</p>
          <ul className={styles.options}>
            {NOTICES.map((n) => (
              <li key={n.id}>
                <div>
                  <h3>{n.label}</h3>
                  <p>{n.text}</p>
                </div>
                <Toggle
                  label={n.label}
                  checked={wantsNotice(n.id)}
                  onChange={(on) => {
                    setNotice(n.id, on);
                    redraw((k) => k + 1);
                  }}
                />
              </li>
            ))}
          </ul>
          <div className="actions">
            <Button size="sm" icon={<Bell size={14} aria-hidden="true" />} onClick={tryNotice}>
              Send a test
            </Button>
            <span className="faint">Nothing appears? Allow Tracer in the notification settings of {system}.</span>
          </div>
        </>
      ) : (
        <p className="muted">The Tracer app for Windows and macOS can show a message when a report is ready. A browser cannot.</p>
      )}
    </section>
  );
}
