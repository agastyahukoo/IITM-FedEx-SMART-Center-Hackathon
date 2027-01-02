import { AlertTriangle, Copy, Info, Minus, Square, X } from "lucide-react";
import { useEffect, useState } from "react";
import { onMac } from "../shell/keys";
import { ask, listen, type Told } from "./host";
import styles from "./WindowBar.module.css";

const FREE = "a, button, input, select, textarea, label, [role=dialog], [role=menu]";

export function WindowBar() {
  const [maximised, setMaximised] = useState(() => window.outerWidth >= window.screen.availWidth);
  const [said, setSaid] = useState<Told | null>(null);
  useEffect(
    () =>
      listen((told) => {
        if (told.maximised !== undefined) setMaximised(told.maximised);
        if (told.text) setSaid(told);
      }),
    [],
  );
  useEffect(() => {
    if (!said || said.kind === "error") return;
    const timer = setTimeout(() => setSaid(null), 9000);
    return () => clearTimeout(timer);
  }, [said]);
  useEffect(() => {
    const hold = (event: MouseEvent) => {
      const row = Number.parseInt(getComputedStyle(document.documentElement).getPropertyValue("--top"), 10);
      if (event.button !== 0 || event.clientY > row || (event.target as Element).closest(FREE)) return;
      event.preventDefault();
      ask(event.detail === 2 ? "maximise" : "drag");
    };
    document.addEventListener("mousedown", hold);
    return () => document.removeEventListener("mousedown", hold);
  }, []);
  const Mark = said?.kind === "info" ? Info : AlertTriangle;
  return (
    <>
      {!onMac && (
        <header className={styles.controls} aria-label="Window">
          <button type="button" aria-label="Minimise" onClick={() => ask("minimise")}>
            <Minus size={16} strokeWidth={1.5} aria-hidden="true" />
          </button>
          <button type="button" aria-label={maximised ? "Restore" : "Maximise"} onClick={() => ask("maximise")}>
            {maximised ? <Copy className={styles.restore} size={13} strokeWidth={1.7} aria-hidden="true" /> : <Square size={12} strokeWidth={1.8} aria-hidden="true" />}
          </button>
          <button type="button" className={styles.close} aria-label="Close" onClick={() => ask("close")}>
            <X size={17} strokeWidth={1.5} aria-hidden="true" />
          </button>
        </header>
      )}
      <div className={styles.said} role="status" aria-live="polite">
        {said && (
          <div className={said.kind === "info" ? undefined : styles.wrong}>
            <Mark size={18} aria-hidden="true" />
            <p>{said.text}</p>
            <button type="button" aria-label="Dismiss message" onClick={() => setSaid(null)}>
              <X size={16} aria-hidden="true" />
            </button>
          </div>
        )}
      </div>
    </>
  );
}
