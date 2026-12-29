import { invoke, isTauri } from "@tauri-apps/api/core";

export const live = {
  configured: async (): Promise<boolean> => {
    if (!isTauri()) return false;
    return invoke<boolean>("live_configured").catch(() => false);
  },
  open: async (): Promise<void> => {
    if (isTauri()) await invoke("open_live").catch(() => undefined);
  },
};
