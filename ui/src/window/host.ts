export type Action = "minimise" | "maximise" | "close" | "drag" | "app" | "import" | "data" | "break" | "repair";

export interface Told {
  maximised?: boolean;
  text?: string;
  kind?: "info" | "warning" | "error";
}

export const inOwnWindow = () => "tracerWindow" in window;

/** The first screens fit a small window. The host makes it larger once, when the app itself appears. */
export function growWindow(): void {
  if (inOwnWindow()) ask("app");
}

export function ask(action: Action): void {
  window.open(`/window/${action}`);
}

export function listen(heard: (told: Told) => void): () => void {
  const receive = (event: Event) => heard((event as CustomEvent<Told>).detail);
  window.addEventListener("tracer-window", receive);
  return () => window.removeEventListener("tracer-window", receive);
}
