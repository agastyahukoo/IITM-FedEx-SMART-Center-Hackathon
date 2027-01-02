import { useSyncExternalStore } from "react";
import { ask, inOwnWindow } from "../window/host";
import { onMac } from "./keys";

export const ACCENTS = [
  { label: "Blue", colour: "#1f6fee" },
  { label: "Violet", colour: "#7c4dff" },
  { label: "Pink", colour: "#d6336c" },
  { label: "Red", colour: "#d13438" },
  { label: "Orange", colour: "#f08c2e" },
  { label: "Green", colour: "#1f7f4c" },
  { label: "Teal", colour: "#0f7d78" },
  { label: "White", colour: "#e8e8e8" },
] as const;

export const SCALES = [80, 90, 100, 110, 125, 150] as const;

const CHOICES = {
  shade: [
    { id: "black", label: "Black" },
    { id: "dark", label: "Dark grey" },
    { id: "dim", label: "Soft grey" },
  ],
  text: [
    { id: "compact", label: "Small" },
    { id: "standard", label: "Standard" },
    { id: "large", label: "Large" },
  ],
  corners: [
    { id: "square", label: "Sharp" },
    { id: "soft", label: "Soft" },
    { id: "round", label: "Round" },
  ],
  motion: [
    { id: "on", label: "On" },
    { id: "off", label: "Off" },
  ],
} as const;

export type Choice = keyof typeof CHOICES;
export const choices = (name: Choice): readonly { id: string; label: string }[] => CHOICES[name];

export interface Look extends Record<Choice, string> {
  accent: string;
  scale: number;
}

export const USUAL: Look = { accent: ACCENTS[0].colour, scale: 100, shade: "dark", text: "standard", corners: "soft", motion: "on" };

const KEY = "tracer:look";
const HEX = /^#[0-9a-f]{6}$/i;

/** Only known values, so that a damaged or older entry cannot spoil the page. */
export function readLook(text: string | null): Look {
  let held: Partial<Record<keyof Look, unknown>> = {};
  try {
    held = (JSON.parse(text ?? "{}") as typeof held | null) ?? {};
  } catch {
    held = {};
  }
  const one = (name: Choice) => choices(name).find((c) => c.id === held[name])?.id ?? USUAL[name];
  return {
    accent: typeof held.accent === "string" && HEX.test(held.accent) ? held.accent : USUAL.accent,
    scale: SCALES.find((s) => s === held.scale) ?? USUAL.scale,
    shade: one("shade"),
    text: one("text"),
    corners: one("corners"),
    motion: one("motion"),
  };
}

type Rgb = [number, number, number];
const WHITE: Rgb = [255, 255, 255];
const INK: Rgb = [17, 17, 17];

const rgb = (hex: string) => [1, 3, 5].map((at) => Number.parseInt(hex.slice(at, at + 2), 16)) as Rgb;
const hex = (colour: Rgb) => "#" + colour.map((c) => Math.round(c).toString(16).padStart(2, "0")).join("");
const mix = (from: Rgb, to: Rgb, part: number) => from.map((c, i) => c + (to[i]! - c) * part) as Rgb;

function light(colour: Rgb): number {
  const [r, g, b] = colour.map((c) => (c / 255 <= 0.03928 ? c / 255 / 12.92 : ((c / 255 + 0.055) / 1.055) ** 2.4)) as Rgb;
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

export function contrast(a: string, b: string): number {
  const [x, y] = [light(rgb(a)), light(rgb(b))];
  return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05);
}

/** Everything that follows from one accent colour. The words on it stay readable whatever it is. */
export function accentColours(accent: string): Record<string, string> {
  const base = rgb(accent);
  const dark = contrast(accent, hex(WHITE)) < 4.5;
  return {
    "--select": hex(base),
    "--select-hover": hex(mix(base, dark ? WHITE : INK, dark ? 0.2 : 0.14)),
    "--select-strong": hex(mix(base, WHITE, 0.2)),
    "--on-select": dark ? hex(INK) : hex(WHITE),
    "--focus-ring": hex(mix(base, WHITE, 0.5)),
  };
}

let now = USUAL;
const watching = new Set<() => void>();

export function useLook(): Look {
  return useSyncExternalStore(
    (changed) => {
      watching.add(changed);
      return () => watching.delete(changed);
    },
    () => now,
  );
}

function show(): void {
  const page = document.documentElement;
  for (const name of Object.keys(CHOICES) as Choice[]) page.dataset[name] = now[name];
  for (const [name, value] of Object.entries(accentColours(now.accent))) page.style.setProperty(name, value);
  if (!inOwnWindow()) return;
  ask(`zoom/${now.scale}`);
  if (!onMac) return;
  // macOS draws its window buttons at their own size, so the room for them must not grow or shrink.
  page.style.setProperty("--top", `${Math.round(5200 / now.scale)}px`);
  page.style.setProperty("--lights", `${Math.round(8400 / now.scale)}px`);
}

export function setLook(next: Partial<Look>): void {
  now = { ...now, ...next };
  show();
  for (const changed of watching) changed();
  try {
    window.localStorage.setItem(KEY, JSON.stringify(now));
  } catch {
    return;
  }
}

export function startLook(): void {
  try {
    now = readLook(window.localStorage.getItem(KEY));
  } catch {
    now = USUAL;
  }
  show();
  if (inOwnWindow()) window.addEventListener("keydown", resize);
}

/** Ctrl or Command with plus, minus and 0, as in a browser. */
function resize(event: KeyboardEvent): void {
  if (!(onMac ? event.metaKey : event.ctrlKey) || event.altKey) return;
  const step = { "+": 1, "=": 1, "-": -1, _: -1 }[event.key] as 1 | -1 | undefined;
  if (!step && event.key !== "0") return;
  event.preventDefault();
  setLook({ scale: step ? scaleStep(now.scale, step) : USUAL.scale });
}

/** The next larger or smaller size of the interface. */
export function scaleStep(scale: number, step: 1 | -1): number {
  const at = SCALES.findIndex((s) => s === scale);
  return SCALES[Math.min(Math.max(at + step, 0), SCALES.length - 1)]!;
}
