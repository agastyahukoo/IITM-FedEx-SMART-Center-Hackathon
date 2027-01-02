import { rehearsing } from "../api";
import { ask, inOwnWindow } from "./host";

const KEY = "tracer:notices";

export const NOTICES = [
  { id: "reports", label: "A report is ready", text: "An investigation has finished and waits for you." },
  { id: "downloads", label: "A model has arrived", text: "A download has finished, or has failed." },
] as const;

type Kind = (typeof NOTICES)[number]["id"];

/** What the person switched off. Everything is on at first. */
function off(): string[] {
  try {
    const held: unknown = JSON.parse(window.localStorage.getItem(KEY) ?? "[]");
    return Array.isArray(held) ? held.map(String) : [];
  } catch {
    return [];
  }
}

export const wantsNotice = (kind: Kind) => !off().includes(kind);

export function setNotice(kind: Kind, on: boolean): void {
  const next = off().filter((k) => k !== kind);
  window.localStorage.setItem(KEY, JSON.stringify(on ? next : [...next, kind]));
}

/** A notification from Windows or macOS, for a person who is looking at something else. */
export function notice(kind: Kind, title: string, body: string, open = ""): void {
  if (inOwnWindow() && !rehearsing() && !document.hasFocus() && wantsNotice(kind)) ask("notify", { title, body, open });
}

export const tryNotice = () => ask("notify", { title: "Tracer can reach you here", body: "You will see a message like this when a report is ready.", open: "" });
