export type Action = "minimise" | "maximise" | "close" | "drag" | "app" | "import" | "data" | "break" | "repair" | "notify" | `zoom/${number}`;

export interface Told {
  maximised?: boolean;
  text?: string;
  kind?: "info" | "warning" | "error";
  /** The page that a notification was about. */
  open?: string;
}

export const inOwnWindow = () => "tracerWindow" in window;

/** The first screens fit a small window. The host makes it larger once, when the app itself appears. */
export function growWindow(): void {
  if (inOwnWindow()) ask("app");
}

export function ask(action: Action, values?: Record<string, string>): void {
  window.open(`/window/${action}${values ? `?${new URLSearchParams(values)}` : ""}`);
}

export function listen(heard: (told: Told) => void): () => void {
  const receive = (event: Event) => heard((event as CustomEvent<Told>).detail);
  window.addEventListener("tracer-window", receive);
  return () => window.removeEventListener("tracer-window", receive);
}

const WRITES = "input, textarea, select, [contenteditable=true], .cm-editor";

/** Tracer has one window, so a link inside it always goes there, whatever key or button was used. */
export function keepOneWindow(): void {
  const follow = (event: MouseEvent) => {
    const link = (event.target as Element).closest?.<HTMLAnchorElement>("a[href^='#']");
    const special = event.type === "auxclick" ? event.button === 1 : event.shiftKey || event.ctrlKey || event.metaKey || event.altKey;
    if (!link || !special) return;
    event.preventDefault();
    window.location.hash = link.hash;
  };
  document.addEventListener("click", follow, true);
  document.addEventListener("auxclick", follow, true);
  // The browser's own menu offers "Open in new window" and "Save as", which mean nothing here.
  document.addEventListener("contextmenu", (event) => {
    if (!(event.target as Element).closest?.(WRITES) && !window.getSelection()?.toString()) event.preventDefault();
  });
  document.addEventListener("dragstart", (event) => {
    if ((event.target as Element).closest?.("a, img, svg")) event.preventDefault();
  });
  listen((told) => {
    if (told.open) window.location.hash = "#" + told.open;
  });
}
