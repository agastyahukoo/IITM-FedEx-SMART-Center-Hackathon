const PREFIX = "tracer.draft.";

export function kept(key: string): string | null {
  try {
    return window.sessionStorage.getItem(PREFIX + key);
  } catch {
    return null;
  }
}

export function keep(key: string, text: string): void {
  try {
    window.sessionStorage.setItem(PREFIX + key, text);
  } catch {
    return;
  }
}

export function forget(key: string): void {
  try {
    window.sessionStorage.removeItem(PREFIX + key);
  } catch {
    return;
  }
}

export function forgetAll(): void {
  try {
    for (const key of Object.keys(window.sessionStorage)) if (key.startsWith(PREFIX)) window.sessionStorage.removeItem(key);
  } catch {
    return;
  }
}
