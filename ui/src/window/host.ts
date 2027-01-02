export type Action = "minimise" | "maximise" | "close" | "drag" | "setup" | "app" | "import" | "data" | "break" | "repair";

export interface Told {
  maximised?: boolean;
  text?: string;
  kind?: "info" | "warning" | "error";
}

export const inOwnWindow = () => "tracerWindow" in window;

let shape: Action | null = null;

/** The first screens fit a small window; the app itself gets a large one. */
export function shapeWindow(next: "setup" | "app"): void {
  if (!inOwnWindow() || shape === next) return;
  shape = next;
  ask(next);
}

export function ask(action: Action): void {
  window.open(`/window/${action}`);
}

export function listen(heard: (told: Told) => void): () => void {
  const receive = (event: Event) => heard((event as CustomEvent<Told>).detail);
  window.addEventListener("tracer-window", receive);
  return () => window.removeEventListener("tracer-window", receive);
}
