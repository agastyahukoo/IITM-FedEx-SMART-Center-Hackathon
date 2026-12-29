const KEY = "tracer:text-size";

export const SIZES = [
  { id: "compact", label: "Compact" },
  { id: "standard", label: "Standard" },
  { id: "large", label: "Large" },
] as const;

export type TextSize = (typeof SIZES)[number]["id"];

export function textSize(): TextSize {
  try {
    const found = window.localStorage.getItem(KEY);
    return SIZES.find((s) => s.id === found)?.id ?? "standard";
  } catch {
    return "standard";
  }
}

export function setTextSize(size: TextSize): void {
  document.documentElement.dataset.text = size;
  try {
    window.localStorage.setItem(KEY, size);
  } catch {
    return;
  }
}
