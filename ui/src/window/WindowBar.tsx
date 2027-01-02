import * as Menu from "@radix-ui/react-dropdown-menu";
import { AlertTriangle, Copy, FolderInput, FolderOpen, Info, LogOut, Minus, Square, Wrench, X, Zap } from "lucide-react";
import { useEffect, useState } from "react";
import { onMac } from "../shell/keys";
import { ask, listen, type Told } from "./host";
import styles from "./WindowBar.module.css";

const MENUS = [
  {
    name: "File",
    items: [
      { action: "import", label: "Add a folder of exports…", icon: FolderInput },
      { action: "data", label: "Open the data folder", icon: FolderOpen },
      { action: "close", label: "Quit Tracer", icon: LogOut },
    ],
  },
  {
    name: "Demo",
    items: [
      { action: "break", label: "Break the demo parcel hub", icon: Zap },
      { action: "repair", label: "Repair the demo parcel hub", icon: Wrench },
    ],
  },
] as const;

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
      const target = event.target as Element;
      if (event.button !== 0 || !(target.closest("[data-drag]") || (event.clientY < 38 && target.closest("aside, .rail"))) || target.closest("a, button")) return;
      event.preventDefault();
      ask(event.detail === 2 ? "maximise" : "drag");
    };
    document.addEventListener("mousedown", hold);
    return () => document.removeEventListener("mousedown", hold);
  }, []);
  const Mark = said?.kind === "info" ? Info : AlertTriangle;
  return (
    <>
      <header className={styles.bar} aria-label="Window" data-drag>
        {!onMac && MENUS.map((menu) => (
          <Menu.Root key={menu.name} modal={false}>
            <Menu.Trigger className={styles.menu}>{menu.name}</Menu.Trigger>
            <Menu.Portal>
              <Menu.Content className="menu" align="start" sideOffset={3}>
                {menu.items.map(({ action, label, icon: Icon }) => (
                  <Menu.Item key={action} onSelect={() => ask(action)}>
                    <Icon size={15} aria-hidden="true" />
                    {label}
                  </Menu.Item>
                ))}
              </Menu.Content>
            </Menu.Portal>
          </Menu.Root>
        ))}
        {!onMac && <div className={styles.controls}>
          <button type="button" aria-label="Minimise" onClick={() => ask("minimise")}>
            <Minus size={16} strokeWidth={1.5} aria-hidden="true" />
          </button>
          <button type="button" aria-label={maximised ? "Restore" : "Maximise"} onClick={() => ask("maximise")}>
            {maximised ? <Copy className={styles.restore} size={13} strokeWidth={1.7} aria-hidden="true" /> : <Square size={12} strokeWidth={1.8} aria-hidden="true" />}
          </button>
          <button type="button" className={styles.close} aria-label="Close" onClick={() => ask("close")}>
            <X size={17} strokeWidth={1.5} aria-hidden="true" />
          </button>
        </div>}
      </header>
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
